"""W6 rows 1 and 1b: revisions are immutable, proven by attempting mutation.

Row 1 drives **every route the app declares** with a document, revision and approval id
substituted into it, then asserts that no revision, content or approval column changed
and that `delivery_documents` changed only `version`, `title`, `archived_at` and
`updated_at`. Enumerating `app.routes` rather than a hand-written list is the point: a
future route that could mutate this history has to be added to the app, and this walk
finds it without being edited.

Row 1b goes under the API to the database itself: **9 raw statements** — `UPDATE` and
`DELETE` against revisions, contents and approvals (6), plus a `project_id` and a
`created_by_user_id` update and a `DELETE` on `delivery_documents` (3) — each of which
must raise, from the migration's triggers on PostgreSQL and from the `after_create` DDL
on SQLite. Raphael marks a failure here **Critical**.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError

from backend.app.main import create_app
from backend.app.models import (
    APPEND_ONLY_MESSAGE,
    DOCUMENT_DELETE_MESSAGE,
    DOCUMENT_UPDATE_MESSAGE,
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
)
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    add_member,
    env as env,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import create_document, decide, upload_revision

#: Columns on `delivery_documents` the §3.4 trigger refuses to change. Everything else
#: on that table (`version`, `title`, `archived_at`, `updated_at`) is allowed to move.
_DOCUMENT_FROZEN = ("id", "project_id", "created_by_user_id", "created_at")


@pytest.fixture
def history(env):
    """A document with two revisions and one decision — one row in every W6 table."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="immutable")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "viewer"), kind="member", key="im1")
    created, _ = create_document(client, settings, pid, key="im-doc")
    document = created["document"]
    csrf = cookie_login(client, "admin")
    decided, _ = decide(
        client,
        settings,
        pid,
        document["id"],
        created["revision"]["id"],
        document["version"],
        csrf=csrf,
        key="im-dec",
    )
    second, _ = upload_revision(
        client, settings, pid, document["id"], decided["document"]["version"], key="im-rev"
    )
    approval_id = decided["approval"]["id"]
    return client, db, settings, pid, document["id"], created["revision"]["id"], approval_id


def _snapshot(db):
    """Every column of every append-only row, plus the frozen document columns."""
    db.expire_all()
    revisions = {
        row.id: {
            column.name: getattr(row, column.name)
            for column in DeliveryDocumentRevision.__table__.columns
        }
        for row in db.scalars(select(DeliveryDocumentRevision)).all()
    }
    contents = {
        row.revision_id: bytes(row.data)
        for row in db.scalars(select(DeliveryDocumentRevisionContent)).all()
    }
    approvals = {
        row.id: {
            column.name: getattr(row, column.name)
            for column in DeliveryDocumentApproval.__table__.columns
        }
        for row in db.scalars(select(DeliveryDocumentApproval)).all()
    }
    documents = {
        row.id: {name: getattr(row, name) for name in _DOCUMENT_FROZEN}
        for row in db.scalars(select(DeliveryDocument)).all()
    }
    return revisions, contents, approvals, documents


def _concrete(template: str, *, document_id: int, revision_id: int, approval_id: int) -> str:
    """Substitute the ids this walk owns into one route template.

    An id parameter whose name names no W6 object gets the document id: it only has to be
    *an* integer for the route to reach its own authorization, and every refusal is as
    good a probe as a success.
    """
    path = template
    for name in ("approval_id", "revision_id", "document_id"):
        value = {"approval_id": approval_id, "revision_id": revision_id, "document_id": document_id}[
            name
        ]
        path = path.replace("{" + name + "}", str(value))
    # Whatever is left is some other object's id; a document id is a valid integer for it.
    while "{" in path:
        start = path.index("{")
        end = path.index("}", start)
        path = path[:start] + str(document_id) + path[end + 1 :]
    return path


def test_row1_no_route_in_the_app_can_mutate_document_history(history):
    """Every declared route, driven with these ids. Nothing in the three append-only
    tables may change, and `delivery_documents` may not change its frozen columns."""
    client, db, settings, pid, document_id, revision_id, approval_id = history
    before = _snapshot(db)
    csrf = cookie_login(client, "admin")

    app = create_app()
    driven = 0
    for route in app.routes:
        template = getattr(route, "path", "")
        if not template.startswith("/api/v1"):
            continue
        for method in sorted(getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}):
            path = _concrete(
                template.replace("{project_id}", str(pid)),
                document_id=document_id,
                revision_id=revision_id,
                approval_id=approval_id,
            )
            sent = headers(settings, "admin", key=f"mut-{method}-{template}", if_match=1)
            sent["X-CSRF-Token"] = csrf
            client.request(method, path, json={} if method != "GET" else None, headers=sent)
            driven += 1
    assert driven > 40, f"only {driven} route/method pairs were driven"

    after = _snapshot(db)
    revisions, contents, approvals, documents = after
    assert revisions == before[0], "a revision column changed"
    assert contents == before[1], "stored content changed"
    assert approvals == before[2], "an approval column changed"
    assert documents == before[3], "a frozen delivery_documents column changed"


def test_row1_the_documents_router_declares_no_mutating_verb_on_history(history):
    """Structural companion: there is no PATCH and no DELETE anywhere on this router, so
    the triggers of §3.4 are a backstop for a bug rather than the design."""
    from backend.app.platform.documents import routes as documents_routes

    verbs = {
        method
        for route in documents_routes.router.routes
        for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}
    }
    assert verbs == {"GET", "POST", "PUT"}, verbs

    source = (
        __import__("pathlib").Path(documents_routes.__file__).read_text()
    )
    for forbidden in ("delete(Delivery", "update(DeliveryDocumentRevision", "update(DeliveryDocumentApproval"):
        assert forbidden not in source, forbidden


# --------------------------------------------------------------------------- #
# Row 1b — the database refuses it, whatever the application does
# --------------------------------------------------------------------------- #


def _append_only(table: str, operation: str) -> str:
    """The exact sentence both engines raise for an append-only table.

    PostgreSQL fills `%` from `TG_TABLE_NAME`/`TG_OP` and SQLite interpolates the same
    two values into its `RAISE(ABORT, …)`, so one expectation covers both — which is the
    point of asserting the message at all (M3): "some `DatabaseError`" also matches a
    PostgreSQL type error from the statement's own literal, and that would pass this gate
    while the trigger was missing.
    """
    return APPEND_ONLY_MESSAGE.format(table=table, operation=operation)


def _blob_literal(dialect: str) -> str:
    """One raw byte, spelled the way each engine spells it.

    `x'00'` is a **bit string** on PostgreSQL, so `SET data = x'00'` failed there with
    "column \"data\" is of type bytea but expression is of type bit" — a type error from
    the statement's own literal, raised before the trigger was ever consulted. The old
    `except DatabaseError: continue` accepted that as proof the trigger worked, which is
    exactly the hole M3 names; with the message now asserted, the literal has to be one
    the engine will actually accept.
    """
    return "x'00'" if dialect == "sqlite" else "decode('00', 'hex')"


def _statements(
    document_id: int, revision_id: int, approval_id: int, dialect: str
) -> list[tuple[str, str, str]]:
    """The 9 statements of row 1b, each as `(label, sql, expected message)`."""
    return [
        (
            "update revision",
            f"UPDATE delivery_document_revisions SET note = 'tampered' WHERE id = {revision_id}",
            _append_only("delivery_document_revisions", "UPDATE"),
        ),
        (
            "delete revision",
            f"DELETE FROM delivery_document_revisions WHERE id = {revision_id}",
            _append_only("delivery_document_revisions", "DELETE"),
        ),
        (
            "update content",
            f"UPDATE delivery_document_revision_contents SET data = {_blob_literal(dialect)} "
            f"WHERE revision_id = {revision_id}",
            _append_only("delivery_document_revision_contents", "UPDATE"),
        ),
        (
            "delete content",
            f"DELETE FROM delivery_document_revision_contents WHERE revision_id = {revision_id}",
            _append_only("delivery_document_revision_contents", "DELETE"),
        ),
        (
            "update approval",
            f"UPDATE delivery_document_approvals SET decision = 'approved' WHERE id = {approval_id}",
            _append_only("delivery_document_approvals", "UPDATE"),
        ),
        (
            "delete approval",
            f"DELETE FROM delivery_document_approvals WHERE id = {approval_id}",
            _append_only("delivery_document_approvals", "DELETE"),
        ),
        (
            "repoint document project",
            f"UPDATE delivery_documents SET project_id = project_id + 1 WHERE id = {document_id}",
            DOCUMENT_UPDATE_MESSAGE,
        ),
        (
            "repoint document author",
            f"UPDATE delivery_documents SET created_by_user_id = created_by_user_id + 1 "
            f"WHERE id = {document_id}",
            DOCUMENT_UPDATE_MESSAGE,
        ),
        (
            "delete document",
            f"DELETE FROM delivery_documents WHERE id = {document_id}",
            DOCUMENT_DELETE_MESSAGE,
        ),
    ]


def test_row1b_nine_raw_statements_are_refused_by_the_database(history):
    """Every one of them raises, on PostgreSQL from the migration's triggers and on
    SQLite from the `after_create` DDL. Collected and reported together, so one broken
    trigger does not hide the other eight."""
    client, db, settings, pid, document_id, revision_id, approval_id = history
    before = _snapshot(db)
    engine = db.get_bind().dialect.name
    allowed: list[str] = []
    wrong: list[tuple[str, str]] = []
    for label, sql, expected in _statements(document_id, revision_id, approval_id, engine):
        db.rollback()
        try:
            db.execute(text(sql))
            db.commit()
        except DatabaseError as exc:
            db.rollback()
            # **The trigger's own sentence, not "some DatabaseError"** (M3). A
            # PostgreSQL type error from the statement's own literal is a `DatabaseError`
            # too, and accepting it would let this gate pass with the trigger missing.
            if expected not in str(getattr(exc, "orig", exc)):
                wrong.append((label, str(getattr(exc, "orig", exc))))
            continue
        allowed.append(label)
    db.rollback()
    assert allowed == [], f"{engine} allowed: {allowed}"
    assert wrong == [], f"{engine} refused for the wrong reason: {wrong}"
    assert _snapshot(db) == before, "a refused statement still changed a row"


def test_row1b_the_permitted_document_columns_are_still_writable(history):
    """The trigger has to be a filter, not a wall: `version`, `title`, `archived_at` and
    `updated_at` must still move, or archiving and every write would be impossible."""
    client, db, settings, pid, document_id, revision_id, approval_id = history
    db.rollback()
    db.execute(
        text(
            "UPDATE delivery_documents SET title = 'renamed', version = version + 1 "
            f"WHERE id = {document_id}"
        )
    )
    db.commit()
    db.expire_all()
    row = db.get(DeliveryDocument, document_id)
    assert row.title == "renamed"
