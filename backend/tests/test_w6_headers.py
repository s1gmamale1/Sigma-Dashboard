"""W6 row 15: the download and archive output contract, including header injection.

"Sanitized" is not an output contract, so this drives both halves of §5.7: what each
family answers, and what the `Content-Disposition` builder does with a hostile stored
name — on the download **and** on both export routes, plus a project slug carrying the
same bytes.

**Why two layers.** Four of the nine names row 15 lists (`CR`, `LF`, `CRLF`, and any
other control byte) **cannot be transmitted** in a `Content-Disposition` part header at
all: a raw CR or LF there terminates the header line, so no client and no test can send
one, and a server that received one would be looking at a different request. Those names
are therefore driven at the two layers that can actually see them — `validate_upload`,
which is what strips them before anything is stored, and `content_disposition`, which
**re-asserts** it and answers a control byte with a 500 rather than a quietly different
filename. The five transmittable names are driven end to end through the real route.
"""

from __future__ import annotations

import io
import json
import re
import zipfile

import pytest
from sqlalchemy import select

from backend.app import document_storage as storage
from backend.app.models import DeliveryProject
from backend.app.platform.documents.headers import (
    UnsanitizedFilename,
    archive_slug,
    content_disposition,
)
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    env as env,
    headers,
    make_project,
)
from backend.tests.test_w6_documents_api import create_document, read_document

#: The nine names of row 15.
HOSTILE_NAMES = (
    "a\rb.txt",
    "a\nb.txt",
    "a\r\nb.txt",
    'a"b.txt',
    "a\\b.txt",
    "a/b.txt",
    'a"; filename="b.txt',
    "x%0d%0aSet-Cookie:%20y.txt",
    "名" * 100 + ".txt",  # 300 bytes of CJK before the extension
)

#: Which of them a client can actually put in a part header.
TRANSMITTABLE = tuple(name for name in HOSTILE_NAMES if "\r" not in name and "\n" not in name)

#: Every header a document download is allowed to carry. Anything else is a header the
#: server did not intend, which is what row 15(c) is about.
_DOWNLOAD_HEADERS = {
    "content-type",
    "content-length",
    "content-disposition",
    "x-content-type-options",
    "etag",
    "cache-control",
    "pragma",
    "access-control-expose-headers",
    "content-security-policy",
}

_FILENAME_STAR = re.compile(r"filename\*=UTF-8''(?P<encoded>[A-Za-z0-9!#$&+\-.^_`|~%]*)$")
_FILENAME = re.compile(r'^attachment; filename="(?P<quoted>(?:[^"\\]|\\.)*)"; ')


def assert_rfc6266(raw: str) -> None:
    """Both halves of §5.7, asserted rather than assumed."""
    assert raw.startswith("attachment; "), raw
    assert _FILENAME.match(raw), raw
    assert _FILENAME_STAR.search(raw), raw
    assert "\r" not in raw and "\n" not in raw, raw


def assert_no_control_bytes(response, header: str = "content-disposition") -> None:
    raw = response.headers[header]
    assert b"\x0d" not in raw.encode("latin-1")
    assert b"\x0a" not in raw.encode("latin-1")


# --------------------------------------------------------------------------- #
# What each family answers
# --------------------------------------------------------------------------- #


def _download(client, settings, pid, document, *, actor="admin"):
    return client.get(
        f"{PREFIX}/{pid}/documents/{document['id']}"
        f"/revisions/{document['latest_revision']['id']}/content",
        headers=headers(settings, actor),
    )


@pytest.fixture
def families(env):
    """One document per *stored* type: text/plain, text/markdown, PDF and PNG."""
    from backend.tests._w6_document_fixtures import jpeg, pdf_document, png

    client, db, settings = env
    project = make_project(client, settings, "admin", slug="headers")
    pid = project["id"]
    made = {}
    for label, payload, filename, media_type in (
        ("text", b"plain text", "notes.txt", "text/plain"),
        ("markdown", b"# markdown", "notes.md", "text/markdown"),
        ("pdf", pdf_document(b"1 0 obj\n<< /Type /Catalog >>\nendobj\n"), "deck.pdf", "application/pdf"),
        ("png", png((9, 7)), "shot.png", "image/png"),
        ("jpeg", jpeg((9, 7)), "photo.jpg", "image/jpeg"),
    ):
        created, _ = create_document(
            client,
            settings,
            pid,
            title=label.title(),
            file_bytes=payload,
            filename=filename,
            media_type=media_type,
            key=f"h-{label}",
        )
        made[label] = created["document"]
    return client, db, settings, pid, made


@pytest.mark.parametrize("label", ["text", "markdown", "pdf", "png", "jpeg"])
def test_row15_every_family_is_an_attachment_with_nosniff(families, label):
    client, db, settings, pid, made = families
    response = _download(client, settings, pid, made[label])
    assert response.status_code == 200, response.text
    assert response.headers["Content-Disposition"].startswith("attachment; ")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"
    assert set(response.headers) <= _DOWNLOAD_HEADERS, set(response.headers)
    assert_rfc6266(response.headers["Content-Disposition"])


def test_row15_only_a_pdf_carries_the_sandbox_csp(families):
    """§4.2 validates PDFs; it does not sanitize them, which is what the sandbox is for."""
    client, db, settings, pid, made = families
    for label in ("text", "markdown", "png", "jpeg"):
        assert "Content-Security-Policy" not in _download(client, settings, pid, made[label]).headers
    assert _download(client, settings, pid, made["pdf"]).headers["Content-Security-Policy"] == (
        "sandbox"
    )


def test_row15_text_is_always_served_text_plain_even_when_stored_as_markdown(families):
    """Never `text/markdown` and never inline: an inline render of stored bytes from the
    app's own origin is a content channel into the session."""
    client, db, settings, pid, made = families
    stored = made["markdown"]["latest_revision"]
    assert stored["content_type"] == "text/markdown"
    assert stored["original_filename"] == "notes.md"
    response = _download(client, settings, pid, made["markdown"])
    assert response.headers["Content-Type"] == "text/plain; charset=utf-8"
    # One deliberate consequence, stated so it does not read as a bug: the `.md` name
    # survives on the download and in the archive, because it is the stored type's.
    assert "notes.md" in response.headers["Content-Disposition"]


def test_row15_a_re_encoded_image_downloads_as_png_with_no_exif(env):
    """Asserted on the **stored bytes**: `icons.normalize_icon` re-encodes from raw
    pixels, so metadata is gone by construction rather than by a stripping pass."""
    from PIL import Image

    client, db, settings = env
    project = make_project(client, settings, "admin", slug="exif")
    pid = project["id"]
    image = Image.new("RGB", (12, 9), (10, 20, 30))
    exif = image.getexif()
    exif[0x010E] = "synthetic description"  # ImageDescription
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes())
    raw = buffer.getvalue()
    assert b"synthetic description" in raw, "the fixture must really carry EXIF"

    created, _ = create_document(
        client,
        settings,
        pid,
        title="Exif",
        file_bytes=raw,
        filename="holiday.JPEG",
        media_type="image/jpeg",
        key="exif-1",
    )
    revision = created["revision"]
    assert revision["content_type"] == "image/png"
    assert revision["original_filename"] == "holiday.png"
    response = _download(client, settings, pid, created["document"])
    assert response.headers["Content-Type"] == "image/png"
    assert b"synthetic description" not in response.content
    assert b"Exif\x00\x00" not in response.content
    assert b"eXIf" not in response.content


# --------------------------------------------------------------------------- #
# Header injection — the stored name
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_row15_sanitization_removes_every_dangerous_byte_from_the_stored_name(name):
    """Layer one: §4.4 is mandatory, so no hostile name can be a stored value."""
    stored = storage.validate_upload(b"plain", "text/plain", name)
    assert "\r" not in stored.filename and "\n" not in stored.filename
    assert "/" not in stored.filename and "\\" not in stored.filename
    assert '"' not in stored.filename
    assert len(stored.filename.encode("utf-8")) <= storage.MAX_FILENAME_BYTES
    assert stored.filename.endswith(".txt")
    # No split codepoint survived the 255-byte truncation.
    stored.filename.encode("utf-8").decode("utf-8")


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_row15_the_header_builder_produces_one_valid_pair_for_every_name(name):
    """Layer two: the builder **re-asserts** sanitization. A control byte is a 500 —
    a stored name still carrying one means §4.4 did not run — and everything else
    renders as a valid RFC 6266 pair."""
    stored = storage.validate_upload(b"plain", "text/plain", name).filename
    assert_rfc6266(content_disposition(stored))
    if "\r" in name or "\n" in name:
        with pytest.raises(UnsanitizedFilename):
            content_disposition(name)


def test_row15_a_name_with_no_surviving_ascii_stem_falls_back_to_document():
    """`document<ext>` when nothing survives the ASCII fallback — including the case
    where only the extension survives, which would otherwise name a bare `.txt`."""
    raw = content_disposition("名.txt")
    assert 'filename="document.txt"' in raw, raw
    assert raw.endswith("filename*=UTF-8''%E5%90%8D.txt"), raw
    # A name with no ASCII at all keeps the fallback stem and loses the extension.
    assert content_disposition("名").startswith('attachment; filename="document"')


@pytest.mark.parametrize("name", TRANSMITTABLE)
def test_row15_a_hostile_name_driven_end_to_end_answers_one_clean_header(env, name):
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="injection")
    pid = project["id"]
    created, _ = create_document(
        client,
        settings,
        pid,
        title="Hostile",
        file_bytes=b"payload",
        filename=name,
        media_type="text/plain",
        key=f"inj-{abs(hash(name))}",
    )
    response = _download(client, settings, pid, created["document"])
    assert response.status_code == 200, response.text
    # (a) exactly one `Content-Disposition`.
    assert len(response.headers.get_list("content-disposition")) == 1
    # (b) no CR and no LF in its raw bytes.
    assert_no_control_bytes(response)
    # (c) no header the server did not intend.
    assert set(response.headers) <= _DOWNLOAD_HEADERS, set(response.headers)
    assert "set-cookie" not in response.headers
    # (d) a valid RFC 6266 pair.
    assert_rfc6266(response.headers["Content-Disposition"])


# --------------------------------------------------------------------------- #
# Header injection — the archive name
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", TRANSMITTABLE)
def test_row15_an_archive_name_is_never_built_from_a_document_name(env, name):
    """§8: an archive name is assembled from constants and ids only, so a hostile stored
    filename cannot reach it at all — which both export routes must demonstrate."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="archives")
    pid = project["id"]
    created, _ = create_document(
        client,
        settings,
        pid,
        title=name,
        file_bytes=b"payload",
        filename=name,
        media_type="text/plain",
        key=f"arch-{abs(hash(name))}",
    )
    for path in (
        f"{PREFIX}/{pid}/documents/export",
        f"{PREFIX}/{pid}/documents/{created['document']['id']}/export",
    ):
        response = client.get(path, headers=headers(settings, "admin"))
        assert response.status_code == 200, response.text
        raw = response.headers["Content-Disposition"]
        assert len(response.headers.get_list("content-disposition")) == 1
        assert_no_control_bytes(response)
        assert_rfc6266(raw)
        assert raw.startswith('attachment; filename="sigma-archives-document')
        # The ASCII fallback is identical to `filename*` whenever the slug is ASCII.
        quoted = _FILENAME.match(raw).group("quoted")
        assert raw.endswith(f"filename*=UTF-8''{quoted}")
        # And the member names inside still carry the sanitized document name.
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            manifest = json.loads(bundle.read(storage.MANIFEST_MEMBER))
        for document in manifest["documents"]:
            for revision in document["revisions"]:
                assert "\r" not in revision["path"] and "\n" not in revision["path"]
                assert revision["path"].count("/") == 2, revision["path"]


@pytest.mark.parametrize("hostile", ["a/b", 'a"b', "a\\b", "a..b", "a\rb", "a\nb", "<a>"])
def test_row15_a_hostile_project_slug_still_produces_a_clean_archive_name(env, hostile):
    """The API accepts no such slug, so the row is written straight into the table — the
    point of §4.4 steps 1-2 on the slug is that a row nobody validated cannot inject."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="hostileslug")
    pid = project["id"]
    create_document(client, settings, pid, key="hs-doc")
    db.execute(
        DeliveryProject.__table__.update()
        .where(DeliveryProject.id == pid)
        .values(slug=hostile)
    )
    db.commit()
    assert db.scalar(select(DeliveryProject.slug).where(DeliveryProject.id == pid)) == hostile

    response = client.get(f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin"))
    assert response.status_code == 200, response.text
    assert len(response.headers.get_list("content-disposition")) == 1
    assert_no_control_bytes(response)
    assert_rfc6266(response.headers["Content-Disposition"])
    safe = archive_slug(hostile)
    assert "/" not in safe and "\\" not in safe and '"' not in safe and ".." not in safe
    assert f"sigma-{safe}-documents-" in response.headers["Content-Disposition"]


def test_the_etag_on_a_download_is_the_documents_version(families):
    client, db, settings, pid, made = families
    document, _ = read_document(client, settings, pid, made["text"]["id"])
    response = _download(client, settings, pid, made["text"])
    assert response.headers["ETag"] == f'"{document["version"]}"'
