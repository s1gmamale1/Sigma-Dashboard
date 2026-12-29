"""W6 documents: the core API contract, plus the drivers its sibling suites share.

Covers rows **2** (idempotent upload replay), **4** (containment and cross-project
denial), **5d** (text byte-exact end to end), **7** (restore keeps history) and **14**
(the archive contract) of `docs/plans/w6-documents-tests.md`, and publishes the
multipart builder and upload helpers the other `test_w6_*` modules import — the same
way `test_w5_timestamps.py` imports `ICON_PNG` from `test_w5_icon_routes.py`.

Everything is synthetic and generated in code: there is not one binary fixture file in
the repository and nothing here reads one.

Runs on SQLite and PostgreSQL 17 through the shared `db_engine` fixture.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import func, select

from backend.app import document_storage as storage
from backend.app.models import (
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
)
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    file_env as file_env,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login

BOUNDARY = "w6-boundary-7f3a"

TEXT = b"# Statement of work\r\nLine two\rno trailing newline"
PNG = None  # built lazily by `png_bytes()`, so importing this module decodes nothing


def png_bytes() -> bytes:
    """A tiny synthetic PNG, built once per process."""
    global PNG
    if PNG is None:
        from backend.tests._w6_document_fixtures import png

        PNG = png((8, 6))
    return PNG


def pdf_bytes() -> bytes:
    from backend.tests._w6_document_fixtures import pdf_document

    return pdf_document(b"1 0 obj\n<< /Type /Catalog >>\nendobj\n")


# --------------------------------------------------------------------------- #
# Multipart drivers
# --------------------------------------------------------------------------- #


def _text_part(name: str, value: str, boundary: str) -> bytes:
    return (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
        f"{value}\r\n"
    ).encode()


def multipart(
    file_bytes: bytes,
    *,
    filename: str = "report.txt",
    media_type: str | None = "text/plain",
    title: str | None = None,
    note: str | None = None,
    boundary: str = BOUNDARY,
    extra_file: bytes | None = None,
    extra_fields: tuple[tuple[str, str], ...] = (),
    repeat_note: bool = False,
    closing: bool = True,
) -> tuple[bytes, str]:
    """One `multipart/form-data` body plus its `Content-Type`, assembled byte by byte.

    Hand-assembled on purpose: `python-multipart` is not installed and nothing in the
    repository can build one, and the ordering assertions need to control exactly where
    each byte sits relative to the boundary.
    """
    chunks: list[bytes] = []
    if title is not None:
        chunks.append(_text_part("title", title, boundary))
    if note is not None:
        chunks.append(_text_part("note", note, boundary))
    if repeat_note:
        chunks.append(_text_part("note", "second", boundary))
    for name, value in extra_fields:
        chunks.append(_text_part(name, value, boundary))
    disposition = f'Content-Disposition: form-data; name="file"; filename="{_escape(filename)}"'
    header = f"--{boundary}\r\n{disposition}\r\n"
    if media_type is not None:
        header += f"Content-Type: {media_type}\r\n"
    chunks.append(header.encode() + b"\r\n" + file_bytes + b"\r\n")
    if extra_file is not None:
        chunks.append(
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="file"; filename="second.txt"\r\n'
                "Content-Type: text/plain\r\n\r\n"
            ).encode()
            + extra_file
            + b"\r\n"
        )
    if closing:
        chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _escape(filename: str) -> str:
    """RFC 2616 quoted-string escaping for the one value a caller controls."""
    return filename.replace("\\", "\\\\").replace('"', '\\"')


def upload_headers(settings, actor, *, content_type, key=None, if_match=None):
    sent = headers(settings, actor, key=key, if_match=if_match)
    sent["Content-Type"] = content_type
    return sent


def create_document(
    client,
    settings,
    project_id,
    *,
    actor="admin",
    title="Statement of work",
    note="",
    file_bytes: bytes = TEXT,
    filename: str = "sow.txt",
    media_type: str = "text/plain",
    key: str | None = None,
    status_code: int = 201,
    code: str | None = None,
):
    body, content_type = multipart(
        file_bytes, filename=filename, media_type=media_type, title=title, note=note
    )
    response = client.post(
        f"{PREFIX}/{project_id}/documents",
        content=body,
        headers=upload_headers(
            settings, actor, content_type=content_type, key=key or f"doc-{project_id}-{title}"
        ),
    )
    return envelope(response, status_code, code=code)["data"], response


def upload_revision(
    client,
    settings,
    project_id,
    document_id,
    version,
    *,
    actor="admin",
    note="",
    file_bytes: bytes = b"second revision",
    filename: str = "sow.txt",
    media_type: str = "text/plain",
    key: str | None = None,
    status_code: int = 200,
    code: str | None = None,
):
    body, content_type = multipart(
        file_bytes, filename=filename, media_type=media_type, note=note
    )
    response = client.put(
        f"{PREFIX}/{project_id}/documents/{document_id}/revisions",
        content=body,
        headers=upload_headers(
            settings,
            actor,
            content_type=content_type,
            key=key or f"rev-{document_id}-{version}",
            if_match=version,
        ),
    )
    return envelope(response, status_code, code=code)["data"], response


def read_document(client, settings, project_id, document_id, *, actor="admin", status_code=200, code=None):
    response = client.get(
        f"{PREFIX}/{project_id}/documents/{document_id}", headers=headers(settings, actor)
    )
    return envelope(response, status_code, code=code)["data"], response


def decide(
    client,
    settings,
    project_id,
    document_id,
    revision_id,
    version,
    *,
    decision="approved",
    note="",
    csrf=None,
    actor="admin",
    key=None,
    status_code=200,
    code=None,
):
    """A decision is cookie-only, so this drives the cookie session by default."""
    sent = {"If-Match": f'"{version}"', "Idempotency-Key": key or f"dec-{revision_id}-{version}"}
    if csrf is not None:
        sent["X-CSRF-Token"] = csrf
    else:
        sent = {**headers(settings, actor, key=sent["Idempotency-Key"], if_match=version)}
    response = client.post(
        f"{PREFIX}/{project_id}/documents/{document_id}/revisions/{revision_id}/decision",
        json={"decision": decision, "note": note},
        headers=sent,
    )
    return envelope(response, status_code, code=code)["data"], response


def restore(
    client,
    settings,
    project_id,
    document_id,
    revision_id,
    version,
    *,
    actor="admin",
    note="",
    key=None,
    status_code=201,
    code=None,
):
    response = client.post(
        f"{PREFIX}/{project_id}/documents/{document_id}/revisions/{revision_id}/restore",
        json={"note": note},
        headers=headers(
            settings, actor, key=key or f"res-{revision_id}-{version}", if_match=version
        ),
    )
    return envelope(response, status_code, code=code)["data"], response


@pytest.fixture
def documents_env(env):
    """A project with one text document, plus a member and a non-member to drive."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="docs")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="dm1")
    add_member(client, settings, pid, user_id(db, "viewer"), kind="member", key="dm2")
    created, _ = create_document(client, settings, pid, key="d1")
    return client, db, settings, pid, created["document"]


# --------------------------------------------------------------------------- #
# The shape of a create
# --------------------------------------------------------------------------- #


def test_a_create_publishes_the_frozen_document_shape(documents_env):
    client, db, settings, pid, document = documents_env
    assert set(document) == {
        "id",
        "project_id",
        "title",
        "archived_at",
        "version",
        "latest_revision_no",
        "revision_count",
        "approvals_total",
        "latest_decision",
        "created_by",
        "created_at",
        "updated_at",
        "latest_revision",
        "allowed_actions",
    }
    assert document["version"] == 1
    assert document["archived_at"] is None
    assert document["latest_revision_no"] == 1
    assert document["revision_count"] == 1
    assert document["approvals_total"] == 0
    assert document["latest_decision"] == "none"
    revision = document["latest_revision"]
    assert set(revision) == {
        "id",
        "document_id",
        "revision_no",
        "content_type",
        "size_bytes",
        "sha256",
        "original_filename",
        "note",
        "restored_from_revision_id",
        "is_latest",
        "created_by",
        "created_at",
        "approval",
        "allowed_actions",
    }
    assert revision["is_latest"] is True
    assert revision["approval"] is None
    assert revision["restored_from_revision_id"] is None
    assert revision["content_type"] == "text/plain"
    assert revision["sha256"] == hashlib.sha256(TEXT).hexdigest()
    assert revision["size_bytes"] == len(TEXT)
    assert revision["original_filename"] == "sow.txt"
    assert set(document["allowed_actions"]) == {
        "document.upload_revision",
        "document.archive",
        "document.unarchive",
        "document.export",
    }
    assert set(revision["allowed_actions"]) == {
        "revision.download",
        "revision.approve",
        "revision.reject",
        "revision.restore",
    }


def test_the_create_response_carries_the_etag_through_the_version_key_hook(documents_env):
    """`_data_version` reads a top-level `version` or `project.version` only, so a
    `{document, revision}` body would answer with **no** `ETag` without the hook."""
    client, db, settings, pid, _document = documents_env
    _data, response = create_document(client, settings, pid, title="Second", key="d2")
    assert response.headers["ETag"] == '"1"'


def test_an_image_stores_as_png_and_a_jpeg_name_becomes_png(documents_env):
    client, db, settings, pid, _document = documents_env
    from backend.tests._w6_document_fixtures import jpeg

    data, _ = create_document(
        client,
        settings,
        pid,
        title="Photo",
        file_bytes=jpeg((10, 8)),
        filename="photo.JPG",
        media_type="image/jpeg",
        key="d-img",
    )
    revision = data["revision"]
    assert revision["content_type"] == "image/png"
    assert revision["original_filename"] == "photo.png"


def test_the_list_publishes_meta_limits_and_the_collection_capability(documents_env):
    client, db, settings, pid, _document = documents_env
    response = client.get(f"{PREFIX}/{pid}/documents", headers=headers(settings, "admin"))
    body = envelope(response, 200)
    assert set(body["meta"]) == {
        "limits",
        "request_max_bytes",
        "max_revisions_per_document",
        "max_title_length",
        "max_note_bytes",
    }
    assert set(body["meta"]["limits"]) == set(storage.DECLARED_MEDIA_TYPES)
    assert body["meta"]["limits"]["text/plain"] == {"max_bytes": 1048576}
    assert body["meta"]["limits"]["image/png"] == {
        "max_bytes": 10485760,
        "max_pixels": 16000000,
    }
    assert set(body["data"]["allowed_actions"]) == {"document.create", "documents.export"}
    assert body["data"]["total"] == 1


def test_archived_documents_are_hidden_by_default_and_listable_on_request(documents_env):
    client, db, settings, pid, document = documents_env
    data_of(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=document["version"]),
        ),
        200,
    )
    default = data_of(
        client.get(f"{PREFIX}/{pid}/documents", headers=headers(settings, "admin")), 200
    )
    assert default["items"] == [] and default["total"] == 0
    included = data_of(
        client.get(
            f"{PREFIX}/{pid}/documents?include_archived=true", headers=headers(settings, "admin")
        ),
        200,
    )
    assert included["total"] == 1
    assert included["items"][0]["archived_at"] is not None


# --------------------------------------------------------------------------- #
# Row 2 — idempotent upload replay
# --------------------------------------------------------------------------- #


def test_row2_sequential_replay_creates_one_revision_and_validates_once(
    documents_env, monkeypatch
):
    """The order of §5.4 is the assertion: fingerprint → `authorized_replay` → validate
    **only on a miss**. Counted per request, not just in total."""
    client, db, settings, pid, _document = documents_env
    from backend.app.platform.documents import routes as documents_routes

    calls: list[int] = []
    real = storage.validate_upload

    def spy(raw, declared, filename):
        calls.append(len(raw))
        return real(raw, declared, filename)

    monkeypatch.setattr(documents_routes.storage, "validate_upload", spy)

    first_data, first = create_document(client, settings, pid, title="Replayed", key="rep-1")
    assert len(calls) == 1, "the first request validates exactly once"
    assert first.headers.get("Idempotency-Replayed") is None

    second_data, second = create_document(client, settings, pid, title="Replayed", key="rep-1")
    assert len(calls) == 1, "the replay must not validate at all"
    assert second.headers["Idempotency-Replayed"] == "true"
    assert second.headers["ETag"] == first.headers["ETag"]
    # The receipt is stored with `sort_keys=True` while the original preserves insertion
    # order, so the two are semantically identical JSON and never byte-identical (§10).
    assert second_data == first_data
    assert second_data["document"]["version"] == 1

    revisions = db.scalar(
        select(func.count())
        .select_from(DeliveryDocumentRevision)
        .where(DeliveryDocumentRevision.document_id == first_data["document"]["id"])
    )
    assert revisions == 1


@pytest.mark.parametrize(
    ("label", "changed"),
    [
        ("title", {"title": "Different"}),
        ("note", {"note": "different"}),
        ("filename", {"filename": "other.txt"}),
        ("declared type", {"media_type": "text/markdown", "filename": "sow.md"}),
        ("bytes", {"file_bytes": b"different bytes"}),
    ],
)
def test_row2_same_key_with_a_different_field_is_refused(documents_env, label, changed):
    client, db, settings, pid, _document = documents_env
    create_document(client, settings, pid, title="Base", key="reuse-1")
    create_document(
        client,
        settings,
        pid,
        title=changed.get("title", "Base"),
        note=changed.get("note", ""),
        filename=changed.get("filename", "sow.txt"),
        media_type=changed.get("media_type", "text/plain"),
        file_bytes=changed.get("file_bytes", TEXT),
        key="reuse-1",
        status_code=409,
        code="IDEMPOTENCY_KEY_REUSED",
    )


def test_row2_a_fresh_key_with_a_stale_if_match_is_412(documents_env):
    """A new key has no receipt, so the version check decides — and the receipt-first
    ordering only protects a retry of a request that already succeeded."""
    client, db, settings, pid, document = documents_env
    upload_revision(client, settings, pid, document["id"], document["version"], key="r-ok")
    upload_revision(
        client,
        settings,
        pid,
        document["id"],
        document["version"],
        key="r-stale",
        status_code=412,
        code="VERSION_CONFLICT",
    )


def test_row2_an_identical_retry_of_a_revision_replays_despite_its_stale_validator(
    documents_env,
):
    """A successful upload bumps `version`, so an identical retry necessarily holds a
    stale validator; a version-first order would answer 412 to a request that succeeded."""
    client, db, settings, pid, document = documents_env
    first_data, first = upload_revision(
        client, settings, pid, document["id"], document["version"], key="r-replay"
    )
    second_data, second = upload_revision(
        client, settings, pid, document["id"], document["version"], key="r-replay"
    )
    assert second.headers["Idempotency-Replayed"] == "true"
    assert second_data == first_data
    assert second.headers["ETag"] == first.headers["ETag"] == '"2"'


# --------------------------------------------------------------------------- #
# Row 4 — containment and cross-project denial
# --------------------------------------------------------------------------- #


@pytest.fixture
def two_projects(env):
    """Project A with two documents, project B with one, admin on both."""
    client, db, settings = env
    a = make_project(client, settings, "admin", slug="alpha", key="pa")
    b = make_project(client, settings, "admin", slug="beta", key="pb")
    first, _ = create_document(client, settings, a["id"], title="A1", key="a1")
    other, _ = create_document(client, settings, a["id"], title="A2", key="a2")
    foreign, _ = create_document(client, settings, b["id"], title="B1", key="b1")
    return client, db, settings, a["id"], b["id"], first, other, foreign


def _revision_routes(pid, document_id, revision_id):
    base = f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision_id}"
    return [
        ("GET", base, None),
        ("GET", f"{base}/content", None),
        ("POST", f"{base}/decision", {"decision": "approved", "note": ""}),
        ("POST", f"{base}/restore", {"note": ""}),
    ]


@pytest.mark.parametrize("source", ["same_project_other_document", "other_project"])
def test_row4_a_revision_from_another_document_is_the_generic_404(two_projects, source):
    client, db, settings, pid, other_pid, first, other, foreign = two_projects
    stranger = other if source == "same_project_other_document" else foreign
    revision_id = stranger["revision"]["id"]
    csrf = cookie_login(client, "admin")
    for method, path, payload in _revision_routes(pid, first["document"]["id"], revision_id):
        sent = headers(settings, "admin", key=f"c-{method}-{path}", if_match=1)
        if payload is not None:
            sent["X-CSRF-Token"] = csrf
            sent.pop("Authorization", None)
        response = client.request(method, path, json=payload, headers=sent)
        body = envelope(response, 404)
        assert body["error"]["message"] == "Not found"
        assert "ETag" not in response.headers
        assert body["data"] is None


def test_row4_a_document_from_another_project_is_the_generic_404(two_projects):
    client, db, settings, pid, other_pid, first, other, foreign = two_projects
    response = client.get(
        f"{PREFIX}/{pid}/documents/{foreign['document']['id']}", headers=headers(settings, "admin")
    )
    envelope(response, 404)
    assert "ETag" not in response.headers


def test_row4_a_manager_of_b_cannot_export_a(two_projects):
    client, db, settings, pid, other_pid, first, other, foreign = two_projects
    manager = user_id(db, "manager")
    add_member(client, settings, other_pid, manager, kind="manager", key="mb")
    envelope(
        client.get(f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "manager")), 404
    )
    envelope(
        client.get(
            f"{PREFIX}/{pid}/documents/{first['document']['id']}/export",
            headers=headers(settings, "manager"),
        ),
        404,
    )


def test_row4_an_export_of_a_foreign_document_under_this_project_is_404(two_projects):
    client, db, settings, pid, other_pid, first, other, foreign = two_projects
    envelope(
        client.get(
            f"{PREFIX}/{pid}/documents/{foreign['document']['id']}/export",
            headers=headers(settings, "admin"),
        ),
        404,
    )


# --------------------------------------------------------------------------- #
# Row 5d — text is byte-exact end to end
# --------------------------------------------------------------------------- #

BYTE_EXACT = b"\xef\xbb\xbffirst\r\nsecond\rthird\xc2\x85no trailing newline"


def test_row5d_text_is_byte_exact_through_store_download_and_export(documents_env):
    """CRLF, a lone CR, a UTF-8 BOM, a NEL and no trailing newline — all preserved.

    Fails the moment any normalization is reintroduced anywhere in the lane.
    """
    client, db, settings, pid, _document = documents_env
    data, _ = create_document(
        client,
        settings,
        pid,
        title="Byte exact",
        file_bytes=BYTE_EXACT,
        filename="exact.txt",
        key="d-exact",
    )
    revision = data["revision"]
    assert revision["sha256"] == hashlib.sha256(BYTE_EXACT).hexdigest()
    assert revision["size_bytes"] == len(BYTE_EXACT)

    document_id = data["document"]["id"]
    download = client.get(
        f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision['id']}/content",
        headers=headers(settings, "admin"),
    )
    assert download.status_code == 200, download.text
    assert download.content == BYTE_EXACT

    import io
    import zipfile

    archive = client.get(
        f"{PREFIX}/{pid}/documents/{document_id}/export", headers=headers(settings, "admin")
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        member = next(name for name in bundle.namelist() if name.startswith("revisions/"))
        assert bundle.read(member) == BYTE_EXACT


# --------------------------------------------------------------------------- #
# Row 7 — restore keeps history
# --------------------------------------------------------------------------- #


def test_row7_restoring_revision_one_over_three_leaves_history_intact(documents_env):
    client, db, settings, pid, document = documents_env
    document_id = document["id"]
    first_revision_id = document["latest_revision"]["id"]
    csrf = cookie_login(client, "admin")

    # r1 is approved by a *different* account, because the uploader may not decide.
    decide(
        client,
        settings,
        pid,
        document_id,
        first_revision_id,
        document["version"],
        decision="approved",
        csrf=csrf,
        key="dec-r1",
    )
    state, _ = read_document(client, settings, pid, document_id)
    second, _ = upload_revision(
        client, settings, pid, document_id, state["version"], file_bytes=b"r2", key="u2"
    )
    third, _ = upload_revision(
        client,
        settings,
        pid,
        document_id,
        second["document"]["version"],
        file_bytes=b"r3",
        key="u3",
    )

    before = {
        row.revision_no: (row.sha256, row.size_bytes, row.content_type)
        for row in db.scalars(
            select(DeliveryDocumentRevision).where(
                DeliveryDocumentRevision.document_id == document_id
            )
        ).all()
    }
    restored, _ = restore(
        client,
        settings,
        pid,
        document_id,
        first_revision_id,
        third["document"]["version"],
        key="res-1",
    )
    db.expire_all()
    after = {
        row.revision_no: (row.sha256, row.size_bytes, row.content_type)
        for row in db.scalars(
            select(DeliveryDocumentRevision).where(
                DeliveryDocumentRevision.document_id == document_id
            )
        ).all()
    }
    for number in (1, 2, 3):
        assert after[number] == before[number], f"revision {number} changed"

    new_revision = restored["revision"]
    assert new_revision["revision_no"] == 4
    assert new_revision["restored_from_revision_id"] == first_revision_id
    assert new_revision["sha256"] == before[1][0]
    assert new_revision["approval"] is None

    # r1 keeps its own approval, and the restore did not move or copy it.
    approvals = db.scalars(select(DeliveryDocumentApproval)).all()
    assert [row.revision_id for row in approvals] == [first_revision_id]

    content = db.scalar(
        select(DeliveryDocumentRevisionContent.data).where(
            DeliveryDocumentRevisionContent.revision_id == new_revision["id"]
        )
    )
    assert bytes(content) == TEXT


def test_row7_restoring_the_latest_revision_is_a_conflict(documents_env):
    client, db, settings, pid, document = documents_env
    restore(
        client,
        settings,
        pid,
        document["id"],
        document["latest_revision"]["id"],
        document["version"],
        key="res-latest",
        status_code=409,
        code="REVISION_ALREADY_LATEST",
    )


# --------------------------------------------------------------------------- #
# Row 14 — the archive contract
# --------------------------------------------------------------------------- #


def _archive(client, settings, pid, document_id, *, action="archive", if_match=None, key=None, actor="admin"):
    sent = headers(settings, actor, key=key, if_match=if_match)
    return client.post(f"{PREFIX}/{pid}/documents/{document_id}/{action}", headers=sent)


def test_row14_archive_requires_if_match_and_refuses_a_stale_one(documents_env):
    client, db, settings, pid, document = documents_env
    envelope(_archive(client, settings, pid, document["id"]), 428, code="IF_MATCH_REQUIRED")
    envelope(
        _archive(client, settings, pid, document["id"], if_match=99),
        412,
        code="VERSION_CONFLICT",
    )


def test_row14_archive_succeeds_without_an_idempotency_key(documents_env):
    client, db, settings, pid, document = documents_env
    body = envelope(
        _archive(client, settings, pid, document["id"], if_match=document["version"]), 200
    )
    assert body["data"]["document"]["archived_at"] is not None
    assert body["data"]["document"]["version"] == 2


def test_row14_a_repeat_archive_is_the_same_document_archived_code(documents_env):
    client, db, settings, pid, document = documents_env
    first = envelope(
        _archive(client, settings, pid, document["id"], if_match=document["version"]), 200
    )["data"]["document"]
    envelope(
        _archive(client, settings, pid, document["id"], if_match=first["version"]),
        409,
        code="DOCUMENT_ARCHIVED",
    )
    # And every other write on it gets the identical code.
    upload_revision(
        client,
        settings,
        pid,
        document["id"],
        first["version"],
        key="u-archived",
        status_code=409,
        code="DOCUMENT_ARCHIVED",
    )


def test_row14_unarchive_is_exempt_and_refuses_an_active_document(documents_env):
    client, db, settings, pid, document = documents_env
    archived = envelope(
        _archive(client, settings, pid, document["id"], if_match=document["version"]), 200
    )["data"]["document"]
    back = envelope(
        _archive(
            client, settings, pid, document["id"], action="unarchive", if_match=archived["version"]
        ),
        200,
    )["data"]["document"]
    assert back["archived_at"] is None
    envelope(
        _archive(
            client, settings, pid, document["id"], action="unarchive", if_match=back["version"]
        ),
        409,
        code="DOCUMENT_NOT_ARCHIVED",
    )


def test_an_archived_document_still_reads_downloads_and_exports(documents_env):
    """Archiving hides, it never withholds (§9)."""
    client, db, settings, pid, document = documents_env
    _archive(client, settings, pid, document["id"], if_match=document["version"])
    read_document(client, settings, pid, document["id"], actor="viewer")
    download = client.get(
        f"{PREFIX}/{pid}/documents/{document['id']}/revisions/"
        f"{document['latest_revision']['id']}/content",
        headers=headers(settings, "viewer"),
    )
    assert download.status_code == 200, download.text
    archive = client.get(
        f"{PREFIX}/{pid}/documents/{document['id']}/export", headers=headers(settings, "viewer")
    )
    assert archive.status_code == 200, archive.text


# --------------------------------------------------------------------------- #
# Decisions, the ordinary path (the race and the credential rules are elsewhere)
# --------------------------------------------------------------------------- #


def test_a_decision_is_recorded_against_its_revision_and_published_once(documents_env):
    client, db, settings, pid, document = documents_env
    csrf = cookie_login(client, "admin")
    data, response = decide(
        client,
        settings,
        pid,
        document["id"],
        document["latest_revision"]["id"],
        document["version"],
        decision="rejected",
        note="needs the signed annexe",
        csrf=csrf,
        key="dec-1",
    )
    assert response.headers["ETag"] == '"2"'
    assert data["approval"]["decision"] == "rejected"
    assert data["approval"]["note"] == "needs the signed annexe"
    assert data["document"]["latest_decision"] == "rejected"
    assert data["document"]["approvals_total"] == 1
    assert data["document"]["latest_revision"]["approval"]["id"] == data["approval"]["id"]


def test_a_rejection_without_a_note_is_a_validation_error(documents_env):
    client, db, settings, pid, document = documents_env
    csrf = cookie_login(client, "admin")
    _data, response = decide(
        client,
        settings,
        pid,
        document["id"],
        document["latest_revision"]["id"],
        document["version"],
        decision="rejected",
        csrf=csrf,
        key="dec-blank",
        status_code=422,
        code="VALIDATION_ERROR",
    )
    assert "errors" in response.json()["error"]["details"]


def test_a_second_decision_on_one_revision_is_refused(documents_env):
    client, db, settings, pid, document = documents_env
    csrf = cookie_login(client, "admin")
    revision_id = document["latest_revision"]["id"]
    first, _ = decide(
        client,
        settings,
        pid,
        document["id"],
        revision_id,
        document["version"],
        csrf=csrf,
        key="dec-first",
    )
    decide(
        client,
        settings,
        pid,
        document["id"],
        revision_id,
        first["document"]["version"],
        csrf=csrf,
        key="dec-second",
        status_code=409,
        code="REVISION_ALREADY_DECIDED",
    )
    assert db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)) == 1


def test_a_superseded_revision_cannot_be_decided(documents_env):
    client, db, settings, pid, document = documents_env
    csrf = cookie_login(client, "admin")
    revision_id = document["latest_revision"]["id"]
    second, _ = upload_revision(
        client, settings, pid, document["id"], document["version"], key="u-super"
    )
    decide(
        client,
        settings,
        pid,
        document["id"],
        revision_id,
        second["document"]["version"],
        csrf=csrf,
        key="d-super",
        status_code=409,
        code="REVISION_NOT_LATEST",
    )


def test_the_uploader_cannot_decide_their_own_revision_unless_they_are_admin(env):
    """D5's `[Proposed]` default: forbidden, except for a Global Admin."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="selfapprove")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="sa1")
    created, _ = create_document(client, settings, pid, actor="manager", key="sa-doc")
    document = created["document"]
    csrf = cookie_login(client, "manager")
    decide(
        client,
        settings,
        pid,
        document["id"],
        document["latest_revision"]["id"],
        document["version"],
        csrf=csrf,
        key="sa-dec",
        status_code=409,
        code="SELF_APPROVAL_FORBIDDEN",
    )
    # The same revision, uploaded by an admin, is decidable by that admin.
    admin_doc, _ = create_document(client, settings, pid, actor="admin", title="Admin", key="sa-doc2")
    admin_csrf = cookie_login(client, "admin")
    decide(
        client,
        settings,
        pid,
        admin_doc["document"]["id"],
        admin_doc["revision"]["id"],
        admin_doc["document"]["version"],
        csrf=admin_csrf,
        key="sa-dec2",
    )
