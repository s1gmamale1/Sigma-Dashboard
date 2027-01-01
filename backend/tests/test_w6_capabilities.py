"""W6 row 10: every published capability equals what the real write answers.

A read-time capability map can only ever *mirror* the write guards, so the "verdict ==
the write's real outcome" test is the only thing holding the two in step — and it has to
drive the actual write, not a second copy of the predicate.

Two things the row names explicitly are covered here rather than implied:

* **A state where two codes of the §5.2 precedence are live at once**, for both the
  decision pair and `revision.restore`. Listing a precedence is worthless unless the
  overlap is tested: that is exactly where a published `reason` and the write's code can
  disagree while every single-refusal case still passes.
* **The 500-revision case**, seeded by inserting revisions directly, because 500 uploads
  is not a test.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import func, select

from backend.app.db import utc_now
from backend.app.models import (
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
)
from backend.app.platform.documents import authority as authz
from backend.app.platform.documents import limits
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import (
    create_document,
    decide,
    read_document,
    restore,
    upload_revision,
)


def _capabilities(client, settings, pid, document_id, *, actor="admin", session=False):
    """`(document.allowed_actions, {revision_no: revision.allowed_actions})`.

    `session=True` reads over the **cookie session the caller already opened** instead of
    a bearer token, which is what every assertion about `revision.approve` /
    `revision.reject` needs: those two keys are gated on the credential kind (§5.5), so a
    bearer read answers `authorized: false, reason: null` whatever the document's state.
    It deliberately does not call `cookie_login` itself — that would mint a fresh CSRF
    token and invalidate the one the test is about to write with.
    """
    if session:
        document = data_of(client.get(f"{PREFIX}/{pid}/documents/{document_id}"), 200)
        revisions = data_of(
            client.get(f"{PREFIX}/{pid}/documents/{document_id}/revisions"), 200
        )["items"]
        return document, {row["revision_no"]: row for row in revisions}
    document, _ = read_document(client, settings, pid, document_id, actor=actor)
    revisions = data_of(
        client.get(
            f"{PREFIX}/{pid}/documents/{document_id}/revisions", headers=headers(settings, actor)
        ),
        200,
    )["items"]
    return document, {row["revision_no"]: row for row in revisions}


def _collection(client, settings, pid, *, actor="admin"):
    return data_of(
        client.get(f"{PREFIX}/{pid}/documents", headers=headers(settings, actor)), 200
    )["allowed_actions"]


@pytest.fixture
def capability_env(env):
    """A project with one document, a manager, a member and a cookie session for each."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="caps")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="cap1")
    add_member(client, settings, pid, user_id(db, "viewer"), kind="member", key="cap2")
    created, _ = create_document(client, settings, pid, key="cap-doc")
    return client, db, settings, pid, created["document"], created["revision"]


# --------------------------------------------------------------------------- #
# The straightforward verdicts
# --------------------------------------------------------------------------- #


def test_a_reader_sees_every_key_with_authorized_false_and_no_reason(capability_env):
    """`authorized: false` **always** carries `reason: null`, so an authority refusal
    stays indistinguishable from what project authority already says (§5.2)."""
    client, db, settings, pid, document, revision = capability_env
    read, revisions = _capabilities(client, settings, pid, document["id"], actor="viewer")
    for key, state in read["allowed_actions"].items():
        if key in ("document.export",):
            assert state == {"authorized": True, "eligible": True, "reason": None}, key
        else:
            assert state == {"authorized": False, "eligible": None, "reason": None}, key
    for key, state in revisions[1]["allowed_actions"].items():
        if key == "revision.download":
            assert state == {"authorized": True, "eligible": True, "reason": None}
        else:
            assert state == {"authorized": False, "eligible": None, "reason": None}, key
    collection = _collection(client, settings, pid, actor="viewer")
    assert collection["document.create"] == {
        "authorized": False,
        "eligible": None,
        "reason": None,
    }
    assert collection["documents.export"] == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }


def test_archive_and_unarchive_publish_the_code_the_write_returns(capability_env):
    client, db, settings, pid, document, revision = capability_env
    read, _ = _capabilities(client, settings, pid, document["id"])
    assert read["allowed_actions"]["document.archive"] == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }
    assert read["allowed_actions"]["document.unarchive"] == {
        "authorized": True,
        "eligible": False,
        "reason": "DOCUMENT_NOT_ARCHIVED",
    }
    # The real write agrees.
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/unarchive",
            headers=headers(settings, "admin", if_match=document["version"]),
        ),
        409,
        code="DOCUMENT_NOT_ARCHIVED",
    )
    archived = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=document["version"]),
        ),
        200,
    )["data"]["document"]
    assert archived["allowed_actions"]["document.archive"] == {
        "authorized": True,
        "eligible": False,
        "reason": "DOCUMENT_ARCHIVED",
    }
    assert archived["allowed_actions"]["document.unarchive"] == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=archived["version"]),
        ),
        409,
        code="DOCUMENT_ARCHIVED",
    )


def test_restore_publishes_already_latest_and_the_write_agrees(capability_env):
    client, db, settings, pid, document, revision = capability_env
    _read, revisions = _capabilities(client, settings, pid, document["id"])
    assert revisions[1]["allowed_actions"]["revision.restore"]["reason"] == "REVISION_ALREADY_LATEST"
    restore(
        client,
        settings,
        pid,
        document["id"],
        revision["id"],
        document["version"],
        key="cap-res",
        status_code=409,
        code="REVISION_ALREADY_LATEST",
    )


def test_a_decision_publishes_each_refusal_in_turn_and_the_write_agrees(capability_env):
    client, db, settings, pid, document, revision = capability_env
    csrf = cookie_login(client, "manager")

    # 1. Undecided latest revision uploaded by somebody else → eligible. Read over the
    # cookie session just opened, because `revision.approve`/`revision.reject` are gated
    # on the credential kind (§5.5) and a bearer read is `authorized: false` by contract.
    _read, revisions = _capabilities(
        client, settings, pid, document["id"], actor="manager", session=True
    )
    for key in ("revision.approve", "revision.reject"):
        assert revisions[1]["allowed_actions"][key] == {
            "authorized": True,
            "eligible": True,
            "reason": None,
        }

    decided, _ = decide(
        client,
        settings,
        pid,
        document["id"],
        revision["id"],
        document["version"],
        csrf=csrf,
        key="cap-dec",
    )
    # 2. Already decided.
    _read, revisions = _capabilities(
        client, settings, pid, document["id"], actor="manager", session=True
    )
    assert revisions[1]["allowed_actions"]["revision.approve"]["reason"] == "REVISION_ALREADY_DECIDED"
    decide(
        client,
        settings,
        pid,
        document["id"],
        revision["id"],
        decided["document"]["version"],
        csrf=csrf,
        key="cap-dec2",
        status_code=409,
        code="REVISION_ALREADY_DECIDED",
    )

    # 3. Superseded.
    second, _ = upload_revision(
        client, settings, pid, document["id"], decided["document"]["version"], key="cap-rev2"
    )
    _read, revisions = _capabilities(
        client, settings, pid, document["id"], actor="manager", session=True
    )
    assert revisions[1]["allowed_actions"]["revision.reject"]["reason"] == "REVISION_NOT_LATEST"
    decide(
        client,
        settings,
        pid,
        document["id"],
        revision["id"],
        second["document"]["version"],
        decision="rejected",
        note="n",
        csrf=csrf,
        key="cap-dec3",
        status_code=409,
        code="REVISION_NOT_LATEST",
    )


def test_self_approval_is_published_to_the_uploader_only(capability_env):
    """The uploader sees `SELF_APPROVAL_FORBIDDEN`; a different manager sees eligible."""
    client, db, settings, pid, document, revision = capability_env
    uploaded, _ = create_document(
        client, settings, pid, actor="manager", title="Manager's", key="cap-self"
    )
    document_id = uploaded["document"]["id"]
    csrf = cookie_login(client, "manager")
    _read, mine = _capabilities(
        client, settings, pid, document_id, actor="manager", session=True
    )
    assert mine[1]["allowed_actions"]["revision.approve"]["reason"] == "SELF_APPROVAL_FORBIDDEN"
    decide(
        client,
        settings,
        pid,
        document_id,
        uploaded["revision"]["id"],
        uploaded["document"]["version"],
        csrf=csrf,
        key="cap-self-dec",
        status_code=409,
        code="SELF_APPROVAL_FORBIDDEN",
    )
    # A Global Admin is exempt (D5's `[Proposed]` default), and publishes that.
    cookie_login(client, "admin")
    _read, theirs = _capabilities(
        client, settings, pid, document_id, actor="admin", session=True
    )
    assert theirs[1]["allowed_actions"]["revision.approve"] == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }


# --------------------------------------------------------------------------- #
# Two codes live at once — the precedence, not just the single refusals
# --------------------------------------------------------------------------- #


def test_an_archived_document_with_a_superseded_revision_publishes_the_document_refusal(
    capability_env,
):
    """`DOCUMENT_ARCHIVED` → `REVISION_NOT_LATEST`: the document-level refusal first.

    Both are live on revision 1 here, which is the only state that can tell the
    precedence apart from "the only check that fired".
    """
    client, db, settings, pid, document, revision = capability_env
    second, _ = upload_revision(
        client, settings, pid, document["id"], document["version"], key="pre-rev2"
    )
    archived = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=second["document"]["version"]),
        ),
        200,
    )["data"]["document"]
    cookie_login(client, "manager")
    _read, revisions = _capabilities(
        client, settings, pid, document["id"], actor="manager", session=True
    )
    assert revisions[1]["allowed_actions"]["revision.approve"]["reason"] == "DOCUMENT_ARCHIVED"
    assert revisions[1]["allowed_actions"]["revision.reject"]["reason"] == "DOCUMENT_ARCHIVED"
    assert revisions[1]["allowed_actions"]["revision.restore"]["reason"] == "DOCUMENT_ARCHIVED"

    csrf = cookie_login(client, "manager")
    decide(
        client,
        settings,
        pid,
        document["id"],
        revision["id"],
        archived["version"],
        csrf=csrf,
        key="pre-dec",
        status_code=409,
        code="DOCUMENT_ARCHIVED",
    )
    restore(
        client,
        settings,
        pid,
        document["id"],
        revision["id"],
        archived["version"],
        key="pre-res",
        status_code=409,
        code="DOCUMENT_ARCHIVED",
    )


def test_a_decided_revision_uploaded_by_the_actor_publishes_already_decided(capability_env):
    """`REVISION_ALREADY_DECIDED` → `SELF_APPROVAL_FORBIDDEN`, both live at once.

    The manager uploaded it and an admin decided it, so the manager reading that revision
    has both refusals available and must be told the earlier one in the precedence.
    """
    client, db, settings, pid, document, revision = capability_env
    uploaded, _ = create_document(
        client, settings, pid, actor="manager", title="Both", key="both-doc"
    )
    document_id = uploaded["document"]["id"]
    admin_csrf = cookie_login(client, "admin")
    decided, _ = decide(
        client,
        settings,
        pid,
        document_id,
        uploaded["revision"]["id"],
        uploaded["document"]["version"],
        csrf=admin_csrf,
        key="both-dec",
    )
    cookie_login(client, "manager")
    _read, revisions = _capabilities(
        client, settings, pid, document_id, actor="manager", session=True
    )
    assert revisions[1]["allowed_actions"]["revision.approve"]["reason"] == "REVISION_ALREADY_DECIDED"
    manager_csrf = cookie_login(client, "manager")
    decide(
        client,
        settings,
        pid,
        document_id,
        uploaded["revision"]["id"],
        decided["document"]["version"],
        csrf=manager_csrf,
        key="both-dec2",
        status_code=409,
        code="REVISION_ALREADY_DECIDED",
    )


# --------------------------------------------------------------------------- #
# The 500-revision cap
# --------------------------------------------------------------------------- #


def _fill_to_cap(db, document_id: int) -> None:
    """Insert revisions straight into the table up to the cap. `INSERT` is not what the
    §3.4 triggers block, and 500 uploads is not a test."""
    author = db.scalar(
        select(DeliveryDocumentRevision.created_by_user_id).where(
            DeliveryDocumentRevision.document_id == document_id
        )
    )
    current = db.scalar(
        select(func.max(DeliveryDocumentRevision.revision_no)).where(
            DeliveryDocumentRevision.document_id == document_id
        )
    )
    payload = b"seeded"
    digest = hashlib.sha256(payload).hexdigest()
    for number in range(current + 1, limits.MAX_REVISIONS_PER_DOCUMENT + 1):
        revision = DeliveryDocumentRevision(
            document_id=document_id,
            revision_no=number,
            content_type="text/plain",
            size_bytes=len(payload),
            sha256=digest,
            original_filename="seeded.txt",
            note="",
            created_by_user_id=author,
            created_at=utc_now(),
        )
        db.add(revision)
        db.flush()
        db.add(DeliveryDocumentRevisionContent(revision_id=revision.id, data=payload))
    db.commit()


def test_row10_a_document_at_the_revision_cap(capability_env):
    client, db, settings, pid, document, revision = capability_env
    _fill_to_cap(db, document["id"])
    read, _ = read_document(client, settings, pid, document["id"])
    assert read["revision_count"] == limits.MAX_REVISIONS_PER_DOCUMENT

    # `document.upload_revision` is *partly* decidable: the bytes still decide whether a
    # well-formed upload is accepted, but at the cap no body can get through, so the read
    # publishes the capacity refusal the write below really answers with.
    assert read["allowed_actions"]["document.upload_revision"] == {
        "authorized": True,
        "eligible": False,
        "reason": "DOCUMENT_REVISION_LIMIT_REACHED",
    }

    page = data_of(
        client.get(
            f"{PREFIX}/{pid}/documents/{document['id']}/revisions?limit=2",
            headers=headers(settings, "admin"),
        ),
        200,
    )["items"]
    latest, previous = page[0], page[1]
    assert latest["is_latest"] is True and previous["is_latest"] is False
    assert latest["allowed_actions"]["revision.restore"]["reason"] == "REVISION_ALREADY_LATEST"
    assert (
        previous["allowed_actions"]["revision.restore"]["reason"]
        == "DOCUMENT_REVISION_LIMIT_REACHED"
    )

    # Both real writes agree.
    restore(
        client,
        settings,
        pid,
        document["id"],
        previous["id"],
        read["version"],
        key="cap-restore",
        status_code=409,
        code="DOCUMENT_REVISION_LIMIT_REACHED",
    )
    upload_revision(
        client,
        settings,
        pid,
        document["id"],
        read["version"],
        key="cap-upload",
        status_code=409,
        code="DOCUMENT_REVISION_LIMIT_REACHED",
    )


# --------------------------------------------------------------------------- #
# `document.upload_revision`: the two refusals the bytes do not decide
# --------------------------------------------------------------------------- #


def _upload_capability(client, settings, pid, document_id, *, actor="admin"):
    read, _ = read_document(client, settings, pid, document_id, actor=actor)
    return read, read["allowed_actions"]["document.upload_revision"]


def test_a_healthy_document_publishes_an_undecidable_upload_and_the_write_gets_through(
    capability_env,
):
    """`eligible: null` is the *residual* case, not the default.

    Nothing about this document refuses an upload, so the bytes are still the only judge
    and the read says so — and the real write accepts a well-formed body, which is what
    makes `null` the honest answer rather than a missing check.
    """
    client, db, settings, pid, document, revision = capability_env
    read, upload = _upload_capability(client, settings, pid, document["id"])
    assert upload == {"authorized": True, "eligible": None, "reason": None}
    upload_revision(client, settings, pid, document["id"], read["version"], key="healthy-rev")


def test_an_archived_document_publishes_the_archived_refusal_and_the_write_agrees(
    capability_env,
):
    """An archived document refuses **every** upload regardless of body (§5.8), so the
    read must publish it: `eligible: null` there let a screen render an Upload control
    whose only possible outcome is 409 `DOCUMENT_ARCHIVED`.
    """
    client, db, settings, pid, document, revision = capability_env
    archived = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=document["version"]),
        ),
        200,
    )["data"]["document"]
    assert archived["allowed_actions"]["document.upload_revision"] == {
        "authorized": True,
        "eligible": False,
        "reason": "DOCUMENT_ARCHIVED",
    }
    _read, upload = _upload_capability(client, settings, pid, document["id"])
    assert upload == {
        "authorized": True,
        "eligible": False,
        "reason": "DOCUMENT_ARCHIVED",
    }
    # The real write agrees, with the same code.
    upload_revision(
        client,
        settings,
        pid,
        document["id"],
        archived["version"],
        key="archived-rev",
        status_code=409,
        code="DOCUMENT_ARCHIVED",
    )


def test_an_archived_document_at_the_cap_publishes_the_document_refusal(capability_env):
    """`DOCUMENT_ARCHIVED` → `DOCUMENT_REVISION_LIMIT_REACHED`, the §5.2 order.

    Both refusals are live here, which is the only state that can tell the precedence
    apart from "the only check that fired" — and `eligible_upload_revision` is the single
    source of that order for the read and for the write.
    """
    client, db, settings, pid, document, revision = capability_env
    _fill_to_cap(db, document["id"])
    archived = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=document["version"]),
        ),
        200,
    )["data"]["document"]
    read, upload = _upload_capability(client, settings, pid, document["id"])
    assert read["revision_count"] == limits.MAX_REVISIONS_PER_DOCUMENT
    assert upload == {
        "authorized": True,
        "eligible": False,
        "reason": "DOCUMENT_ARCHIVED",
    }
    upload_revision(
        client,
        settings,
        pid,
        document["id"],
        archived["version"],
        key="archived-cap-rev",
        status_code=409,
        code="DOCUMENT_ARCHIVED",
    )


def test_an_unauthorized_reader_never_learns_why_an_upload_would_be_refused(capability_env):
    """`authorized: false` keeps `{false, null, null}` even once a *specific* code exists.

    A member reading an archived document would otherwise be told `DOCUMENT_ARCHIVED` on a
    key it has no authority for — the one thing §5.2's "an unauthorized action never
    carries a reason" exists to prevent.
    """
    client, db, settings, pid, document, revision = capability_env
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin", if_match=document["version"]),
        ),
        200,
    )
    _read, upload = _upload_capability(client, settings, pid, document["id"], actor="viewer")
    assert upload == {"authorized": False, "eligible": None, "reason": None}


# --------------------------------------------------------------------------- #
# Export eligibility
# --------------------------------------------------------------------------- #


def test_export_eligibility_tracks_the_ceiling_and_the_write_agrees(capability_env, monkeypatch):
    """Both halves read the ceiling off `limits` at call time, so lowering it moves the
    published capability and the real write together."""
    client, db, settings, pid, document, revision = capability_env
    monkeypatch.setattr(limits, "EXPORT_MAX_BYTES", 1)
    read, _ = _capabilities(client, settings, pid, document["id"])
    assert read["allowed_actions"]["document.export"]["reason"] == "EXPORT_TOO_LARGE"
    assert _collection(client, settings, pid)["documents.export"]["reason"] == "EXPORT_TOO_LARGE"
    envelope(
        client.get(
            f"{PREFIX}/{pid}/documents/{document['id']}/export", headers=headers(settings, "admin")
        ),
        413,
        code="EXPORT_TOO_LARGE",
    )
    envelope(
        client.get(f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")),
        413,
        code="EXPORT_TOO_LARGE",
    )


def test_an_empty_project_publishes_export_empty_and_the_write_agrees(env):
    """The caller who most needs this is the one with an empty page, which is exactly the
    early-return path a conditional lookup would skip."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="emptycaps")
    collection = _collection(client, settings, project["id"])
    assert collection["documents.export"] == {
        "authorized": True,
        "eligible": False,
        "reason": "EXPORT_EMPTY",
    }
    envelope(
        client.get(
            f"{PREFIX}/{project['id']}/documents/export", headers=headers(settings, "admin")
        ),
        409,
        code="EXPORT_EMPTY",
    )


def test_an_empty_project_under_a_zero_ceiling_still_publishes_export_empty(env, monkeypatch):
    """`EXPORT_EMPTY` → `EXPORT_TOO_LARGE`: nothing selected is not a size problem.

    The two are mutually exclusive in every reachable state, so the overlap has to be
    manufactured — a ceiling of zero documents against a project with zero documents is
    the one state where both readings apply, and the earlier code must win on both the
    read and the write.
    """
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="zeroceiling")
    monkeypatch.setattr(limits, "EXPORT_MAX_DOCUMENTS", 0)
    monkeypatch.setattr(limits, "EXPORT_MAX_REVISIONS", 0)
    monkeypatch.setattr(limits, "EXPORT_MAX_BYTES", 0)
    assert _collection(client, settings, project["id"])["documents.export"]["reason"] == "EXPORT_EMPTY"
    envelope(
        client.get(
            f"{PREFIX}/{project['id']}/documents/export", headers=headers(settings, "admin")
        ),
        409,
        code="EXPORT_EMPTY",
    )


# --------------------------------------------------------------------------- #
# A meta-test, so a new refusal cannot ship without an overlap case
# --------------------------------------------------------------------------- #


def test_every_eligibility_predicate_with_two_codes_has_an_overlap_test():
    """Read the codes out of each predicate's source and demand that any predicate able
    to answer more than one code is named in the overlap list below.

    Derived from source rather than listed, so a predicate that grows a second code fails
    here instead of shipping with an untested precedence.
    """
    import ast
    import inspect

    overlap_tested = {
        "eligible_revision_decision",
        "eligible_revision_restore",
        "eligible_upload_revision",
        "eligible_export",
    }
    multi: set[str] = set()
    for name in dir(authz):
        if not name.startswith("eligible_"):
            continue
        tree = ast.parse(inspect.getsource(getattr(authz, name)).lstrip())
        codes = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isupper()
        }
        if len(codes) > 1:
            multi.add(name)
    assert multi, "no eligibility predicate was found at all"
    assert multi <= overlap_tested, sorted(multi - overlap_tested)
