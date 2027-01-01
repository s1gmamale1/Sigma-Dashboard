"""W6 rows 6, 6b and 8: the export bundle, the audited-read protocol and the audit trail.

Row 6 is the §8 round-trip, driven exactly as the owner-verification procedure in that
section is: `SHA256SUMS` against every member, the manifest's own digest against
`X-Sigma-Manifest-SHA256`, and every manifest entry against the ZIP members *and*
against the database. Plus the three cases the plan names — a **spool ceiling** reached
after a passing preflight, a **preflight** measured on encoded manifest bytes rather than
on a character estimate, and a **snapshot** held across a concurrent write.

Row 6b is the audited-read protocol of §7: a forced audit-write failure answers 503 with
no body and leaves no row, a forced assembly failure writes no row, a success writes
exactly one row whose `bytes` is the response body length, and the SQLite snapshot is
*proved* to be an explicit driver transaction rather than assumed.

Row 8 is the audit trail itself: one row per §7 action with the right actor, project,
resource and detail; writes audit in the same transaction as their effect, so a
rolled-back write leaves none.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import zipfile

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.app import document_storage as storage
from backend.app.db import utc_now
from backend.app.models import AuditLog, DeliveryDocument, DeliveryDocumentRevision
from backend.app.platform.delivery.concurrency import is_write_contention
from backend.app.platform.documents import audited
from backend.app.platform.documents import export as export_mod
from backend.app.platform.documents import limits
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    env as env,
    envelope,
    file_env as file_env,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import (
    TEXT,
    create_document,
    decide,
    restore,
    upload_revision,
)


@pytest.fixture
def export_env(env):
    """A project with two documents: one with three revisions and a decision, one plain."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="exports")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "viewer"), kind="member", key="ex1")
    first, _ = create_document(client, settings, pid, title="Contract", key="ex-d1")
    document = first["document"]
    csrf = cookie_login(client, "admin")
    decided, _ = decide(
        client,
        settings,
        pid,
        document["id"],
        first["revision"]["id"],
        document["version"],
        decision="approved",
        note="signed",
        csrf=csrf,
        key="ex-dec",
    )
    second, _ = upload_revision(
        client,
        settings,
        pid,
        document["id"],
        decided["document"]["version"],
        file_bytes=b"revision two",
        key="ex-r2",
    )
    restored, _ = restore(
        client,
        settings,
        pid,
        document["id"],
        first["revision"]["id"],
        second["document"]["version"],
        key="ex-res",
    )
    other, _ = create_document(
        client, settings, pid, title="Plan", filename="plan.md", media_type="text/markdown",
        file_bytes=b"# plan\n", key="ex-d2",
    )
    return client, db, settings, pid, document["id"], other["document"]["id"]


def _bundle(client, settings, path, *, actor="admin"):
    response = client.get(path, headers=headers(settings, actor))
    assert response.status_code == 200, response.text
    return response, zipfile.ZipFile(io.BytesIO(response.content))


# --------------------------------------------------------------------------- #
# Row 6 — the round-trip
# --------------------------------------------------------------------------- #


def test_row6_the_bundle_verifies_against_itself_and_against_the_database(export_env):
    client, db, settings, pid, document_id, other_id = export_env
    response, bundle = _bundle(client, settings, f"{PREFIX}/{pid}/documents/export")

    names = set(bundle.namelist())
    assert storage.MANIFEST_MEMBER in names and storage.CHECKSUMS_MEMBER in names
    content_members = {name for name in names if name.startswith("revisions/")}
    assert names == content_members | {storage.MANIFEST_MEMBER, storage.CHECKSUMS_MEMBER}

    raw_manifest = bundle.read(storage.MANIFEST_MEMBER)
    digest = hashlib.sha256(raw_manifest).hexdigest()
    assert response.headers["X-Sigma-Manifest-SHA256"] == digest
    assert response.headers["Content-Type"] == "application/zip"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Disposition"].startswith("attachment; filename=")
    assert "sigma-exports-documents-" in response.headers["Content-Disposition"]

    # (1) every member, `manifest.json` included — and no line for `SHA256SUMS` itself.
    lines = bundle.read(storage.CHECKSUMS_MEMBER).decode("utf-8").splitlines()
    listed = {}
    for line in lines:
        hex_digest, _, path = line.partition("  ")
        listed[path] = hex_digest
    assert set(listed) == content_members | {storage.MANIFEST_MEMBER}
    assert listed[storage.MANIFEST_MEMBER] == digest
    for path, hex_digest in listed.items():
        assert hashlib.sha256(bundle.read(path)).hexdigest() == hex_digest, path

    # (3) every manifest entry against the members, and no member outside the manifest.
    manifest = json.loads(raw_manifest)
    assert manifest["schema_version"] == export_mod.SCHEMA_VERSION
    assert manifest["exporter_user_id"] == user_id(db, "admin")
    assert manifest["project"] == {"id": pid, "slug": "exports"}
    seen = set()
    for document in manifest["documents"]:
        for revision in document["revisions"]:
            path = revision["path"]
            seen.add(path)
            payload = bundle.read(path)
            assert hashlib.sha256(payload).hexdigest() == revision["sha256"], path
            assert len(payload) == revision["size_bytes"], path
    assert seen == content_members

    # …and against the database: the pairs, `latest_revision_no`, and every approval.
    rows = db.execute(
        select(
            DeliveryDocumentRevision.document_id,
            DeliveryDocumentRevision.revision_no,
            DeliveryDocumentRevision.sha256,
        )
    ).all()
    assert {(row[0], row[1]) for row in rows} == {
        (revision["document_id"], revision["revision_no"])
        for document in manifest["documents"]
        for revision in document["revisions"]
    }
    for document in manifest["documents"]:
        stored = db.get(DeliveryDocument, document["id"])
        assert document["title"] == stored.title
        assert document["version"] == stored.version
        assert document["latest_revision_no"] == max(
            revision["revision_no"] for revision in document["revisions"]
        )
    decisions = {
        revision["revision_no"]: revision["approval"]
        for document in manifest["documents"]
        if document["id"] == document_id
        for revision in document["revisions"]
    }
    assert decisions[1]["decision"] == "approved" and decisions[1]["note"] == "signed"
    assert decisions[2] is None and decisions[3] is None
    # User ids only: no usernames, display names or emails anywhere in the bundle.
    assert "username" not in raw_manifest.decode("utf-8")


def test_row6_a_restored_revision_exports_the_same_bytes_under_its_own_member(export_env):
    client, db, settings, pid, document_id, other_id = export_env
    _response, bundle = _bundle(
        client, settings, f"{PREFIX}/{pid}/documents/{document_id}/export"
    )
    manifest = json.loads(bundle.read(storage.MANIFEST_MEMBER))
    assert [document["id"] for document in manifest["documents"]] == [document_id]
    revisions = {r["revision_no"]: r for r in manifest["documents"][0]["revisions"]}
    assert revisions[3]["restored_from_revision_id"] == revisions[1]["id"]
    assert revisions[3]["sha256"] == revisions[1]["sha256"]
    assert bundle.read(revisions[3]["path"]) == bundle.read(revisions[1]["path"]) == TEXT
    # `revision_no` leads every member name, so the two never collide.
    assert revisions[1]["path"] != revisions[3]["path"]


def test_row6_an_empty_project_export_is_a_conflict_not_an_empty_archive(env):
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="nodocs")
    envelope(
        client.get(f"{PREFIX}/{project['id']}/documents/export", headers=headers(settings, "admin")),
        409,
        code="EXPORT_EMPTY",
    )


def test_row6_the_spool_ceiling_is_enforced_after_a_passing_preflight(export_env, monkeypatch):
    """Fault injection, as the plan now specifies: the serializer is made to report more
    bytes written than the preflight charged, so the **second** stage is what refuses.

    `bytes_written` is the one frozen return value §8's final check reads, so overriding
    it is exactly the fault "a bundle that preflights under the ceiling spools over it".
    """
    client, db, settings, pid, document_id, other_id = export_env
    real = storage.build_export_zip

    def oversized(entries, manifest, *, spool):
        written, digest = real(entries, manifest, spool=spool)
        assert written < limits.EXPORT_MAX_BYTES, "the preflight must have passed"
        return limits.EXPORT_MAX_BYTES + 1, digest

    monkeypatch.setattr(export_mod.storage, "build_export_zip", oversized)
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    refusal = envelope(response, 413, code="EXPORT_TOO_LARGE")
    assert refusal["error"]["details"] == {
        "max_documents": limits.EXPORT_MAX_DOCUMENTS,
        "max_revisions": limits.EXPORT_MAX_REVISIONS,
        "max_bytes": limits.EXPORT_MAX_BYTES,
    }
    # Nothing was sent: the refusal is a JSON envelope, not a truncated archive.
    assert response.headers["content-type"] == "application/json"
    assert "X-Sigma-Manifest-SHA256" not in response.headers
    # And it is not audited: a failed read writes no row (§7).
    assert _audit_rows(db, "delivery.document.exported") == []


def test_row6_the_preflight_measures_encoded_manifest_bytes_not_characters(export_env, monkeypatch):
    """A 2000-**byte** Unicode note is ~500 characters, and JSON-escaping expands it
    again; charging a character count would understate the metadata by several times.

    Seeded by inserting revisions directly — 500 uploads is not a test — and then driven
    against a ceiling lowered to sit between the stored bytes and the stored bytes plus
    the measured metadata, so only a byte-measured preflight refuses it.
    """
    client, db, settings, pid, document_id, other_id = export_env
    note = "€" * 666  # 1998 bytes of UTF-8, inside the 2000-byte cap
    assert len(note.encode("utf-8")) <= limits.MAX_NOTE_BYTES
    _seed_revisions(db, document_id, count=120, note=note)

    plan = export_mod.plan_export(
        db,
        project=_project_of(db, pid),
        document_id=document_id,
        exporter_user_id=user_id(db, "admin"),
        exported_at=utc_now(),
    )
    encoded = storage.serialize_manifest(plan.manifest)
    naive_characters = sum(
        len(revision["note"]) for document in plan.manifest["documents"] for revision in document["revisions"]
    )
    assert len(encoded) > 3 * naive_characters, (len(encoded), naive_characters)

    monkeypatch.setattr(limits, "EXPORT_MAX_BYTES", plan.stored_bytes + 1024)
    # Both halves of the preflight are over the lowered ceiling, and they have to be
    # asserted separately: the published count-based bound (§5.2) is checked first and
    # dominates, so a 413 alone would no longer tell you the *measured* manifest was
    # charged at all — which is the thing this test is named after.
    assert (
        limits.export_size_bound(
            document_count=plan.document_count,
            revision_count=plan.revision_count,
            stored_bytes=plan.stored_bytes,
        )
        > limits.EXPORT_MAX_BYTES
    )
    assert plan.stored_bytes + len(encoded) > limits.EXPORT_MAX_BYTES, (
        plan.stored_bytes,
        len(encoded),
    )
    envelope(
        client.get(
            f"{PREFIX}/{pid}/documents/{document_id}/export", headers=headers(settings, "admin")
        ),
        413,
        code="EXPORT_TOO_LARGE",
    )


def _project_of(db, project_id):
    from backend.app.models import DeliveryProject

    return db.get(DeliveryProject, project_id)


def _seed_revisions(db: Session, document_id: int, *, count: int, note: str) -> None:
    """Insert revisions straight into the table. `INSERT` is not what §3.4 blocks."""
    from backend.app.models import DeliveryDocumentRevisionContent

    start = db.scalar(
        select(func.max(DeliveryDocumentRevision.revision_no)).where(
            DeliveryDocumentRevision.document_id == document_id
        )
    )
    author = db.scalar(select(DeliveryDocumentRevision.created_by_user_id).where(
        DeliveryDocumentRevision.document_id == document_id
    ))
    payload = b"seeded revision"
    digest = hashlib.sha256(payload).hexdigest()
    for offset in range(count):
        revision = DeliveryDocumentRevision(
            document_id=document_id,
            revision_no=start + 1 + offset,
            content_type="text/plain",
            size_bytes=len(payload),
            sha256=digest,
            original_filename="seeded.txt",
            note=note,
            created_by_user_id=author,
            created_at=utc_now(),
        )
        db.add(revision)
        db.flush()
        db.add(DeliveryDocumentRevisionContent(revision_id=revision.id, data=payload))
    db.commit()


def test_row6_the_count_ceilings_refuse_before_anything_is_assembled(export_env, monkeypatch):
    client, db, settings, pid, document_id, other_id = export_env
    monkeypatch.setattr(limits, "EXPORT_MAX_REVISIONS", 2)
    calls: list[int] = []
    monkeypatch.setattr(
        export_mod.storage,
        "build_export_zip",
        lambda *a, **k: calls.append(1) or (0, ""),
    )
    envelope(
        client.get(
            f"{PREFIX}/{pid}/documents/{document_id}/export", headers=headers(settings, "admin")
        ),
        413,
        code="EXPORT_TOO_LARGE",
    )
    assert calls == [], "nothing may be assembled once the preflight refuses"


# --------------------------------------------------------------------------- #
# Row 6 — the snapshot
# --------------------------------------------------------------------------- #


def test_row6_the_bundle_is_consistent_with_one_point_in_time(file_env):
    """A second session renames the document while the export holds its snapshot.

    Expectations differ by engine, and neither is skipped. PostgreSQL's `REPEATABLE READ`
    lets the rename commit inside the window and the bundle still describes the rows the
    snapshot read. SQLite has no such isolation: the rename serializes behind the
    snapshot's read transaction and cannot commit inside the window at all, which the
    test asserts from the recorded outcome rather than inferring. Either way the bundle
    is internally consistent with one point in time, which is the contract.
    """
    client, factory, settings = file_env
    with factory() as setup:
        project = make_project(client, settings, "admin", slug="snapshot")
        pid = project["id"]
        del setup
    created, _ = create_document(client, settings, pid, title="Before", key="snap-1")
    document_id = created["document"]["id"]

    entered = threading.Event()
    release = threading.Event()
    real = export_mod.write_archive

    def hooked(plan, spool):
        entered.set()
        # **The wait's result is the assertion** (M3): a timed-out wait would let the
        # export run on anyway and the rival's outcome below would describe a window
        # that had already closed, so a passing test would prove nothing.
        released = release.wait(timeout=10)
        outcome["released"] = released
        assert released, "the export was never released; the window had already closed"
        return real(plan, spool)

    from backend.app.platform.documents import routes as documents_routes

    documents_routes.export_mod.write_archive = hooked
    outcome: dict[str, object] = {}
    try:
        def run_export():
            try:
                outcome["response"] = client.get(
                    f"{PREFIX}/{pid}/documents/{document_id}/export",
                    headers=headers(settings, "admin"),
                )
            except Exception as exc:  # noqa: BLE001 - recorded, then asserted on
                outcome["error"] = exc

        worker = threading.Thread(target=run_export, daemon=True)
        worker.start()
        assert entered.wait(timeout=10), "the export never reached its assembly step"

        with factory() as rival:
            if rival.get_bind().dialect.name == "sqlite":
                # Bounded, so a serialized writer reports rather than hanging the suite.
                rival.execute(text("PRAGMA busy_timeout = 250"))
            try:
                rival.execute(
                    text("UPDATE delivery_documents SET title = 'After' WHERE id = :id"),
                    {"id": document_id},
                )
                rival.commit()
                outcome["rename"] = "committed"
            except OperationalError as exc:
                # **Serialization, specifically** (M3): only SQLite's own busy/locked
                # error counts. Catching every exception would have read a typo, a
                # missing column or a trigger refusal as "the engine serialized us",
                # which is the one thing this arm is supposed to establish.
                rival.rollback()
                assert is_write_contention(exc), str(getattr(exc, "orig", exc))
                outcome["rename"] = "serialized"
    finally:
        release.set()
        documents_routes.export_mod.write_archive = real
        worker.join(timeout=15)
        assert not worker.is_alive(), "the export thread never finished"

    assert "error" not in outcome, outcome.get("error")
    assert outcome.get("released") is True, outcome
    response = outcome["response"]
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        manifest = json.loads(bundle.read(storage.MANIFEST_MEMBER))
    titles = [document["title"] for document in manifest["documents"]]
    assert titles == ["Before"], (titles, outcome["rename"])

    dialect = "sqlite" if os.environ.get("SIGMA_TEST_PG_URL") is None else "postgresql"
    if dialect == "postgresql":
        assert outcome["rename"] == "committed", outcome
    else:
        assert outcome["rename"] == "serialized", outcome


# --------------------------------------------------------------------------- #
# Row 6b — the audited-read protocol
# --------------------------------------------------------------------------- #


def _audit_rows(db, action: str):
    db.rollback()
    return db.scalars(select(AuditLog).where(AuditLog.action == action)).all()


def test_row6b_a_forced_audit_write_failure_is_503_with_nothing_sent(export_env, monkeypatch):
    client, db, settings, pid, document_id, other_id = export_env

    def explode(*args, **kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(audited, "audit", explode)
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    refusal = envelope(response, 503, code="WRITE_CONFLICT_RETRY")
    assert refusal["error"]["details"] == {"attempts": limits.AUDIT_WRITE_ATTEMPTS}
    assert response.headers["Retry-After"] == "1"
    assert response.headers["content-type"] == "application/json"
    assert "X-Sigma-Manifest-SHA256" not in response.headers
    assert _audit_rows(db, "delivery.document.exported") == []


def test_row6b_a_forced_assembly_failure_writes_no_audit_row(export_env, monkeypatch):
    client, db, settings, pid, document_id, other_id = export_env

    def explode(*args, **kwargs):
        raise RuntimeError("synthetic assembly failure")

    monkeypatch.setattr(export_mod.storage, "build_export_zip", explode)
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    envelope(response, 500, code="INTERNAL_ERROR")
    assert _audit_rows(db, "delivery.document.exported") == []


def test_row6b_a_successful_export_writes_exactly_one_row_whose_bytes_is_the_body(export_env):
    client, db, settings, pid, document_id, other_id = export_env
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    assert response.status_code == 200, response.text
    rows = _audit_rows(db, "delivery.document.exported")
    assert len(rows) == 1
    detail = json.loads(rows[0].detail_json)
    assert detail["bytes"] == len(response.content)
    assert detail["manifest_sha256"] == response.headers["X-Sigma-Manifest-SHA256"]
    assert detail["document_count"] == 2
    assert rows[0].resource == f"delivery_project:{pid}"
    assert rows[0].project_id == pid
    assert rows[0].actor_user_id == user_id(db, "admin")


def test_row6b_a_download_writes_exactly_one_row_whose_bytes_is_the_body(export_env):
    client, db, settings, pid, document_id, other_id = export_env
    revision = db.scalar(
        select(DeliveryDocumentRevision).where(
            DeliveryDocumentRevision.document_id == document_id,
            DeliveryDocumentRevision.revision_no == 1,
        )
    )
    response = client.get(
        f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision.id}/content",
        headers=headers(settings, "admin"),
    )
    assert response.status_code == 200, response.text
    rows = _audit_rows(db, "delivery.document.downloaded")
    assert len(rows) == 1
    detail = json.loads(rows[0].detail_json)
    assert detail["bytes"] == len(response.content) == revision.size_bytes
    assert detail["sha256"] == revision.sha256
    assert detail["document_id"] == document_id
    assert rows[0].resource == f"delivery_document_revision:{revision.id}"


def test_row6b_a_refused_download_is_not_audited(export_env):
    """The audit table cannot be grown by somebody who cannot read anything (§7)."""
    client, db, settings, pid, document_id, other_id = export_env
    revision = db.scalar(
        select(DeliveryDocumentRevision).where(
            DeliveryDocumentRevision.document_id == document_id
        )
    )
    envelope(
        client.get(
            f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision.id}/content",
            headers=headers(settings, "viewer2"),
        ),
        404,
    )
    assert _audit_rows(db, "delivery.document.downloaded") == []


def test_row6b_the_snapshot_is_an_explicit_driver_transaction(db_engine):
    """SQLAlchemy's own "BEGIN (implicit)" is a no-op for pysqlite, so the only honest
    check is the driver's own flag — asserted here rather than assumed."""
    with Session(db_engine) as session:
        session.execute(select(func.count()).select_from(AuditLog)).one()
        dialect = session.get_bind().dialect.name
        audited.begin_snapshot(session)
        if dialect == "sqlite":
            assert audited.snapshot_open(session) is True
        else:
            # PostgreSQL always has a transaction here; the isolation level is the part
            # that matters, and it is what `begin_snapshot` set.
            level = session.execute(text("SHOW transaction_isolation")).scalar()
            assert level == "repeatable read", level
        session.rollback()


# --------------------------------------------------------------------------- #
# Row 8 — the audit trail
# --------------------------------------------------------------------------- #


def test_row8_every_write_action_writes_exactly_one_row_with_the_right_detail(export_env):
    client, db, settings, pid, document_id, other_id = export_env
    by_action = {}
    for row in db.scalars(select(AuditLog).where(AuditLog.project_id == pid)).all():
        by_action.setdefault(row.action, []).append(row)

    expected = {
        "delivery.document.created": {"title", "revision_id", "revision_no", "sha256", "size_bytes", "content_type"},
        "delivery.document.revision_added": {
            "document_id", "revision_no", "sha256", "size_bytes", "content_type",
            "version_before", "version_after",
        },
        "delivery.document.decision": {
            "document_id", "decision", "revision_no", "version_before", "version_after"
        },
        "delivery.document.restored": {"document_id", "restored_from_revision_id", "revision_no"},
    }
    for action, keys in expected.items():
        rows = by_action.get(action, [])
        assert len(rows) == (2 if action == "delivery.document.created" else 1), action
        for row in rows:
            assert set(json.loads(row.detail_json)) == keys, action
            assert row.project_id == pid
            assert row.actor_user_id == user_id(db, "admin")
            assert row.resource.startswith("delivery_document")
            # Free text is never audited: it is in the tables, and duplicating it widens
            # the blast radius of any later audit export (§7).
            assert "note" not in json.loads(row.detail_json)


def test_row8_archive_and_unarchive_are_both_audited(export_env):
    client, db, settings, pid, document_id, other_id = export_env
    document = db.get(DeliveryDocument, other_id)
    archived = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{other_id}/archive",
            headers=headers(settings, "admin", if_match=document.version),
        ),
        200,
    )["data"]["document"]
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{other_id}/unarchive",
            headers=headers(settings, "admin", if_match=archived["version"]),
        ),
        200,
    )
    for action in ("delivery.document.archived", "delivery.document.unarchived"):
        rows = _audit_rows(db, action)
        assert len(rows) == 1, action
        assert set(json.loads(rows[0].detail_json)) == {"version_before", "version_after"}


def test_row8_a_rolled_back_write_leaves_no_audit_row(export_env):
    """Writes audit in the same transaction as their effect (§7)."""
    client, db, settings, pid, document_id, other_id = export_env
    before = len(_audit_rows(db, "delivery.document.revision_added"))
    upload_revision(
        client,
        settings,
        pid,
        document_id,
        99,
        key="rolled-back",
        status_code=412,
        code="VERSION_CONFLICT",
    )
    assert len(_audit_rows(db, "delivery.document.revision_added")) == before


def test_row8_every_decision_on_a_document_is_one_indexed_query(export_env):
    """The join rides `ix_delivery_document_revisions_document`; there is no
    denormalized `document_id` on the approvals table (§3.5)."""
    client, db, settings, pid, document_id, other_id = export_env
    from backend.app.models import DeliveryDocumentApproval

    statement = (
        select(DeliveryDocumentApproval)
        .join(
            DeliveryDocumentRevision,
            DeliveryDocumentRevision.id == DeliveryDocumentApproval.revision_id,
        )
        .where(DeliveryDocumentRevision.document_id == document_id)
        .order_by(DeliveryDocumentRevision.revision_no)
    )
    statements: list[str] = []
    from sqlalchemy import event

    engine = db.get_bind()

    def record(conn, cursor, sql, parameters, context, executemany):
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", record)
    try:
        rows = db.scalars(statement).all()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(rows) == 1
    assert len(statements) == 1, statements
