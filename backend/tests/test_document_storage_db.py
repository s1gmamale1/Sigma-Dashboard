"""`read_revision_content` against the real W6 tables, on both engines.

Split out of `test_document_storage.py` because it is the only part of the
Donatello storage lane that needs a database: §4.4's other functions are pure.

`document_storage` imports the ORM classes lazily *inside*
`read_revision_content`, which is what made the module usable before the tables
existed. They exist now, so this file no longer skips itself when they are
missing: a renamed or deleted class fails here instead of quietly taking the
whole file out of the run.

SQLite by default, PostgreSQL with `SIGMA_TEST_PG_URL` set — the `db_engine`
fixture in conftest decides, and `test_the_engine_under_test_is_the_configured_one`
proves which one actually ran, because §12's rule is that a silent SQLite
fallback must never pass as the PostgreSQL case.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from backend.app import document_storage as storage
from backend.app import models
from backend.app.document_storage import DocumentContentMissing, read_revision_content
from backend.tests import _w6_document_fixtures as fixtures
from backend.tests._pg_helper import PG_URL_ENV

#: The four ORM class names plan §3 freezes. Asserted rather than skipped on:
#: the schema has landed, so a renamed class is a contract break this file has
#: to fail on, not a reason to stop running.
W6_MODELS = (
    "DeliveryDocument",
    "DeliveryDocumentRevision",
    "DeliveryDocumentRevisionContent",
    "DeliveryDocumentApproval",
)


def test_the_orm_classes_plan_3_freezes_are_all_present() -> None:
    missing = [name for name in W6_MODELS if not hasattr(models, name)]
    assert not missing, f"plan §3 names these classes: {missing} are gone or renamed"

SYNTHETIC_HASH = "$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsynt"


@pytest.fixture
def db(db_engine: Engine) -> Iterator[Session]:
    with Session(db_engine) as session:
        yield session


@pytest.fixture
def world(db: Session) -> dict[str, int]:
    """A committed project, an author and one document to hang revisions off."""
    author = models.User(
        username="w6-document-author",
        display_name="Author",
        password_hash=SYNTHETIC_HASH,
        role="manager",
    )
    db.add(author)
    db.flush()
    project = models.DeliveryProject(
        slug="w6-document-project", name="W6 Document Project", created_by_user_id=author.id
    )
    db.add(project)
    db.flush()
    document = models.DeliveryDocument(
        project_id=project.id,
        title="Statement of work",
        created_by_user_id=author.id,
        version=1,
    )
    db.add(document)
    db.commit()
    return {"author": author.id, "project": project.id, "document": document.id}


def _add_revision(
    db: Session,
    world: dict[str, int],
    revision_no: int,
    stored: storage.StoredDocument,
    *,
    with_content: bool = True,
) -> int:
    """Append one revision (and, unless told otherwise, its contents row)."""
    revision = models.DeliveryDocumentRevision(
        document_id=world["document"],
        revision_no=revision_no,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        original_filename=stored.filename,
        note="",
        created_by_user_id=world["author"],
        created_at=datetime.now(UTC),
    )
    db.add(revision)
    db.flush()
    if with_content:
        db.add(
            models.DeliveryDocumentRevisionContent(
                revision_id=revision.id, data=stored.data
            )
        )
    db.commit()
    return revision.id


@pytest.mark.parametrize(
    ("declared", "builder"),
    [
        ("text/plain", lambda: "﻿line one\r\nline two\rno trailing newline".encode()),
        ("text/markdown", lambda: b"# synthetic\n\n- one\n"),
        ("application/pdf", lambda: fixtures.pdf_document(b"1 0 obj<</Type/Catalog>>endobj")),
        ("image/png", fixtures.png),
        ("image/jpeg", fixtures.jpeg),
        ("image/webp", fixtures.webp),
    ],
)
def test_read_revision_content_round_trips_the_exact_stored_bytes(
    db: Session, world: dict[str, int], declared: str, builder: object
) -> None:
    """The bytes come back byte for byte, with the **stored** type and the digest
    the API published — including the text cases, where the digest is over the
    bytes as uploaded (§4.1, row 5d)."""
    stored = storage.validate_upload(builder(), declared, "fixture")  # type: ignore[operator]
    revision_id = _add_revision(db, world, 1, stored)

    db.expire_all()
    data, content_type, sha256 = read_revision_content(db, revision_id)

    assert data == stored.data
    assert content_type == stored.content_type
    assert sha256 == stored.sha256 == hashlib.sha256(data).hexdigest()
    assert isinstance(data, bytes), "memoryview on some drivers; the seam returns bytes"
    assert content_type in storage.STORED_MEDIA_TYPES


def test_it_reads_the_revision_the_caller_named_and_not_another(
    db: Session, world: dict[str, int]
) -> None:
    """Revisions are append-only and a document holds many; the SELECT keys on
    the revision id, so revision 2's bytes are never revision 1's."""
    first = storage.validate_upload(b"first revision\n", "text/plain", "a.txt")
    second = storage.validate_upload(b"second revision\n", "text/plain", "a.txt")
    first_id = _add_revision(db, world, 1, first)
    second_id = _add_revision(db, world, 2, second)

    assert read_revision_content(db, first_id)[0] == first.data
    assert read_revision_content(db, second_id)[0] == second.data


def test_a_missing_contents_row_raises_document_content_missing(
    db: Session, world: dict[str, int]
) -> None:
    """§3.3: a revision whose contents row is missing is a **500**, not a 404 —
    a 404 would hide a corrupted aggregate behind "not found"."""
    stored = storage.validate_upload(b"orphaned revision\n", "text/plain", "a.txt")
    revision_id = _add_revision(db, world, 1, stored, with_content=False)

    with pytest.raises(DocumentContentMissing) as caught:
        read_revision_content(db, revision_id)
    assert str(revision_id) in str(caught.value)


def test_an_unknown_revision_id_raises_the_same_system_fault(
    db: Session, world: dict[str, int]
) -> None:
    """The route has already established that the revision exists and is
    contained by the document (§3.6), so reaching here with an unknown id is a
    bug in the route, not a 404 for the caller to read."""
    with pytest.raises(DocumentContentMissing):
        read_revision_content(db, 10_000_000)


def test_the_read_is_a_plain_column_select_and_builds_no_orm_objects(
    db: Session, world: dict[str, int]
) -> None:
    """No identity map entry, no relationship load: the content bytes must not
    end up pinned in a session that then holds them for the rest of the request.
    """
    stored = storage.validate_upload(fixtures.png(), "image/png", "diagram.png")
    revision_id = _add_revision(db, world, 1, stored)

    db.expunge_all()
    assert not db.identity_map.keys()
    read_revision_content(db, revision_id)
    loaded = {type(instance).__name__ for instance in db.identity_map.values()}
    assert loaded == set(), f"the SELECT materialized ORM instances: {loaded}"


def test_the_truncate_guard_is_back_on_after_the_fixture_emptied_the_database(
    db: Session, world: dict[str, int]
) -> None:
    """This file's database *is* truncated between tests, which the W6 tables refuse.

    `_pg_helper.truncate_all` switches the four ``BEFORE TRUNCATE`` guards off and
    straight back on around its own statement, inside the transaction its database-identity
    check already guards. "Back on" is the half that could silently rot: a fixture that
    left them disabled would turn a production guarantee off for the rest of the session
    and every test asserting it would still pass, because nothing else truncates.

    On this session's **own** connection, inside a savepoint. `world` re-read its rows
    after committing them, so the fixture session is sitting in a transaction holding
    ACCESS SHARE on these tables; a TRUNCATE wanting ACCESS EXCLUSIVE from a second
    connection would wait on it for the length of the run. The savepoint is what lets the
    refusal be undone without losing the fixture's transaction, and `lock_timeout` bounds
    any lock this test did not anticipate instead of hanging again.
    """
    if not os.environ.get(PG_URL_ENV):
        pytest.skip("SQLite has no TRUNCATE, so there is no guard to re-enable")

    db.execute(text("SET LOCAL lock_timeout = '5s'"))
    savepoint = db.begin_nested()
    with pytest.raises(DBAPIError) as caught:
        db.execute(text("TRUNCATE TABLE delivery_documents CASCADE"))
    savepoint.rollback()

    orig = caught.value.orig
    assert models.DOCUMENT_TRUNCATE_MESSAGE.format(table="delivery_documents") in str(orig)
    assert getattr(orig, "sqlstate", None) == "P0001", (
        f"refused as SQLSTATE {getattr(orig, 'sqlstate', None)}, not a trigger's"
        " RAISE EXCEPTION — a lock timeout would be 55P03"
    )
    # And the fixture's own TRUNCATE really did run: `world` is the only document here.
    assert db.scalar(select(func.count()).select_from(models.DeliveryDocument)) == 1


def test_the_engine_under_test_is_the_configured_one(db: Session) -> None:
    """§12: a `requires_pg` fixture that silently fell back to SQLite would make
    the PostgreSQL half vacuous, so the dialect is probed rather than assumed."""
    dialect = db.get_bind().dialect.name
    assert dialect == ("postgresql" if os.environ.get(PG_URL_ENV) else "sqlite")
