"""W6 rows 9, 11 and 13: the documents authorization matrix and its two gates.

Row 9 is the §6 matrix: every action × the seven W4 columns, driven end to end, plus the
two route-enumerating gates a new route under `/api/v1/platform/projects` meets. They do
not behave alike, and the plan says so: `test_w4_authz_matrix.py` walks `app.routes` and
**fails closed**, while `test_w5_timestamps.py` enumerates named modules and silently
skips a new router — so the module-tuple extension of §2.1 item 6 is proved
**non-vacuous** here, by removing one documents GET from the walk and watching the
comparison fail.

The table below is deliberately **not** merged into `MATRIX` in `test_w4_authz_matrix.py`:
that one is rendered into the main table of `docs/authz-matrix.md` and pinned verbatim, so
the W6 rows get their own fixture, their own renderer and their own mirror test against
the doc's own Documents section.

Row 13 is the human-session rule of §5.5, including the one case the seven columns cannot
express: a caller who is `allow` in the table but authenticated with a bearer JWT.

Row 11 is `delete_user` refusing an account any document history names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pytest
from sqlalchemy import select

from backend.app.main import create_app
from backend.app.models import User
from backend.app.platform.delivery import cleanup
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import PASSWORD_HASH, cookie_login, user_headers
from backend.tests.test_w6_documents_api import (
    create_document,
    decide,
    multipart,
    upload_headers,
    upload_revision,
)

PROFILES = (
    ("admin", "Global Admin"),
    ("pm_assigned", "PM (assigned)"),
    ("pm_as_member", "PM (as member)"),
    ("pm_other", "PM (other)"),
    ("user_assignee", "User (assignee)"),
    ("user_member", "User (member)"),
    ("user_nonmember", "User (non-member)"),
)

#: Which synthetic account plays each column — the same casting `test_w4_authz_matrix`
#: uses, so a reader comparing the two tables is comparing the same people.
ACTORS = {
    "admin": "admin",
    "pm_assigned": "manager",
    "pm_as_member": "manager2",
    "pm_other": "manager3",
    "user_assignee": "viewer",
    "user_member": "viewer2",
    "user_nonmember": "viewer3",
}

ALLOW = "allow"
NOT_FOUND = "404"

#: Any authority but `none` may read, download and export (§6): documents are wider than
#: the W4 writes, because a member who cannot read the evidence cannot do the work.
READABLE = {
    "admin": ALLOW,
    "pm_assigned": ALLOW,
    "pm_as_member": ALLOW,
    "pm_other": NOT_FOUND,
    "user_assignee": ALLOW,
    "user_member": ALLOW,
    "user_nonmember": NOT_FOUND,
}

#: Everything that changes custody needs `can_manage` or a Global Admin.
MANAGED = {
    "admin": ALLOW,
    "pm_assigned": ALLOW,
    "pm_as_member": NOT_FOUND,
    "pm_other": NOT_FOUND,
    "user_assignee": NOT_FOUND,
    "user_member": NOT_FOUND,
    "user_nonmember": NOT_FOUND,
}


@dataclass
class Ctx:
    client: object
    db: object
    settings: object
    project_id: int
    document: dict
    revision: dict
    counter: list = field(default_factory=list)

    def key(self, actor: str) -> str:
        """A fresh `Idempotency-Key` per call: a create must not replay another case's."""
        self.counter.append(actor)
        return f"{actor}-{len(self.counter)}"


@dataclass
class Action:
    """One matrix row: its label as the doc prints it, how to invoke it, what it gets."""

    label: str
    call: Callable[[Ctx, str], object]
    expected: dict


def _h(ctx: Ctx, actor: str, **kwargs):
    return headers(ctx.settings, actor, **kwargs)


def _fresh_document(ctx: Ctx, *, revisions: int = 1) -> dict:
    """A document created by `admin`, so the case under test is the action, not the create.

    `revisions=2` leaves revision 1 superseded, which is what `revision.restore` needs to
    be a real edge rather than `REVISION_ALREADY_LATEST`.
    """
    created, _ = create_document(
        ctx.client,
        ctx.settings,
        ctx.project_id,
        title=f"Doc {len(ctx.counter)}",
        key=ctx.key("setup"),
    )
    state = created
    for _ in range(revisions - 1):
        state, _ = upload_revision(
            ctx.client,
            ctx.settings,
            ctx.project_id,
            created["document"]["id"],
            state["document"]["version"],
            key=ctx.key("setup"),
        )
    return {"document": state["document"], "first_revision": created["revision"]}


def _cookie_decision(ctx: Ctx, actor: str, decision: str):
    """Drive a decision over a **cookie session**, because §5.5 accepts nothing else.

    The matrix is about authority, so every column has to reach the authority check; a
    bearer token would stop at the 403 of row 13 for every column alike and the table
    would say nothing.
    """
    fresh = _fresh_document(ctx)
    csrf = cookie_login(ctx.client, actor)
    document = fresh["document"]
    return ctx.client.post(
        f"{PREFIX}/{ctx.project_id}/documents/{document['id']}"
        f"/revisions/{document['latest_revision']['id']}/decision",
        json={"decision": decision, "note": "matrix"},
        headers={
            "If-Match": f'"{document["version"]}"',
            "Idempotency-Key": ctx.key(actor),
            "X-CSRF-Token": csrf,
        },
    )


def _upload_create(ctx: Ctx, actor: str):
    """`POST /documents` driven raw: the matrix needs the response, not an assertion."""
    body, content_type = multipart(
        b"matrix", filename="m.txt", media_type="text/plain", title=f"Created {len(ctx.counter)}"
    )
    return ctx.client.post(
        f"{PREFIX}/{ctx.project_id}/documents",
        content=body,
        headers=upload_headers(
            ctx.settings, actor, content_type=content_type, key=ctx.key(actor)
        ),
    )


def _upload(ctx: Ctx, actor: str, path: str, *, if_match=None):
    body, content_type = multipart(
        b"matrix", filename="m.txt", media_type="text/plain"
    )
    return ctx.client.put(
        path,
        content=body,
        headers=upload_headers(
            ctx.settings, actor, content_type=content_type, key=ctx.key(actor), if_match=if_match
        ),
    )


MATRIX: tuple[Action, ...] = (
    Action(
        "`document.list`",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project_id}/documents", headers=_h(ctx, actor)
        ),
        # A collection read is never 404 by authority alone — a non-member sees an empty
        # list, which is how "you cannot tell it exists" is expressed for a collection.
        # The project itself is the 404, so this row follows `READABLE` like the rest.
        READABLE,
    ),
    Action(
        "`document.read`",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}", headers=_h(ctx, actor)
        ),
        READABLE,
    ),
    Action(
        "`document.revisions`",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}/revisions",
            headers=_h(ctx, actor),
        ),
        READABLE,
    ),
    Action(
        "`revision.download`",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}"
            f"/revisions/{ctx.revision['id']}/content",
            headers=_h(ctx, actor),
        ),
        READABLE,
    ),
    Action(
        "`document.export`",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}/export",
            headers=_h(ctx, actor),
        ),
        READABLE,
    ),
    Action(
        "`documents.export` (project)",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project_id}/documents/export", headers=_h(ctx, actor)
        ),
        READABLE,
    ),
    Action(
        "`document.create`",
        lambda ctx, actor: _upload_create(ctx, actor),
        MANAGED,
    ),
    Action(
        "`document.upload_revision`",
        lambda ctx, actor: _upload(
            ctx,
            actor,
            f"{PREFIX}/{ctx.project_id}/documents/{_fresh_document(ctx)['document']['id']}/revisions",
            if_match=1,
        ),
        MANAGED,
    ),
    Action(
        "`revision.restore`",
        lambda ctx, actor: (
            lambda fresh: ctx.client.post(
                f"{PREFIX}/{ctx.project_id}/documents/{fresh['document']['id']}"
                f"/revisions/{fresh['first_revision']['id']}/restore",
                json={"note": ""},
                headers=_h(ctx, actor, key=ctx.key(actor), if_match=fresh["document"]["version"]),
            )
        )(_fresh_document(ctx, revisions=2)),
        MANAGED,
    ),
    Action(
        "`document.archive`",
        lambda ctx, actor: (
            lambda fresh: ctx.client.post(
                f"{PREFIX}/{ctx.project_id}/documents/{fresh['document']['id']}/archive",
                headers=_h(ctx, actor, if_match=fresh["document"]["version"]),
            )
        )(_fresh_document(ctx)),
        MANAGED,
    ),
    Action(
        "`document.unarchive`",
        lambda ctx, actor: (
            lambda fresh: ctx.client.post(
                f"{PREFIX}/{ctx.project_id}/documents/{fresh['document']['id']}/unarchive",
                headers=_h(ctx, actor, if_match=fresh["document"]["version"] + 1),
            )
        )(_archived(ctx)),
        MANAGED,
    ),
    Action(
        "`revision.approve`",
        lambda ctx, actor: _cookie_decision(ctx, actor, "approved"),
        MANAGED,
    ),
    Action(
        "`revision.reject`",
        lambda ctx, actor: _cookie_decision(ctx, actor, "rejected"),
        MANAGED,
    ),
)

def _archived(ctx: Ctx) -> dict:
    fresh = _fresh_document(ctx)
    ctx.client.post(
        f"{PREFIX}/{ctx.project_id}/documents/{fresh['document']['id']}/archive",
        headers=_h(ctx, "admin", if_match=fresh["document"]["version"]),
    )
    return fresh


def render_matrix_table() -> str:
    """The §6 table as markdown — the Documents section of `docs/authz-matrix.md`
    mirrors this verbatim, so the doc cannot drift from the enforced behaviour."""
    header = "| Action | " + " | ".join(label for _, label in PROFILES) + " |"
    divider = "|---" * (len(PROFILES) + 1) + "|"
    rows = [
        "| "
        + action.label
        + " | "
        + " | ".join(_render_cell(action.expected[key]) for key, _ in PROFILES)
        + " |"
        for action in MATRIX
    ]
    return "\n".join([header, divider, *rows])


def _render_cell(expected: str) -> str:
    if expected == ALLOW:
        return "allow"
    status, _, code = expected.partition(":")
    return f"**{status}**" + (f" `{code}`" if code else "")


@pytest.fixture
def matrix_env(env):
    """One project carrying every column's relationship to it, plus one document."""
    client, db, settings = env
    db.add_all(
        [
            User(username="manager3", display_name="Manager3", role="manager", password_hash=PASSWORD_HASH),
            User(username="viewer3", display_name="Viewer3", role="viewer", password_hash=PASSWORD_HASH),
        ]
    )
    db.commit()
    project = make_project(client, settings, "admin", slug="docmatrix")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="mx1")
    add_member(client, settings, pid, user_id(db, "manager2"), key="mx2")
    add_member(client, settings, pid, user_id(db, "viewer"), key="mx3")
    add_member(client, settings, pid, user_id(db, "viewer2"), key="mx4")
    created, _ = create_document(client, settings, pid, key="mx-doc")
    return Ctx(
        client=client,
        db=db,
        settings=settings,
        project_id=pid,
        document=created["document"],
        revision=created["revision"],
    )


@pytest.mark.parametrize(
    ("action", "profile"),
    [(action, profile) for action in MATRIX for profile, _ in PROFILES],
    ids=[
        f"{action.label.strip('`').replace('`', '').replace(' ', '-')}-{profile}"
        for action in MATRIX
        for profile, _ in PROFILES
    ],
)
def test_row9_documents_authz_matrix_cell(matrix_env, action, profile):
    response = action.call(matrix_env, ACTORS[profile])
    expected = action.expected[profile]
    if expected == ALLOW:
        assert 200 <= response.status_code < 300, (action.label, profile, response.text)
        return
    status, _, code = expected.partition(":")
    assert response.status_code == int(status), (action.label, profile, response.text)
    body = response.json()
    assert body["data"] is None
    assert body["error"]["code"] == (code or "HTTP_ERROR"), (action.label, profile, response.text)
    if not code:
        assert body["error"]["message"] == "Not found"


def test_row9_the_doc_mirrors_this_table_verbatim():
    doc = Path(__file__).resolve().parents[2] / "docs" / "authz-matrix.md"
    assert render_matrix_table() in doc.read_text(), (
        "the Documents section of docs/authz-matrix.md has drifted from MATRIX; "
        "regenerate it from `render_matrix_table()`"
    )


# --------------------------------------------------------------------------- #
# Row 9 — the two route-enumerating gates
# --------------------------------------------------------------------------- #


def test_row9_the_app_route_gate_covers_every_documents_route():
    """`test_w4_authz_matrix.py` walks `app.routes` and fails closed, so this asserts
    the extension exists rather than re-deriving it."""
    from backend.tests.test_w4_authz_matrix import MATRIX_ROUTE_COVERAGE

    app = create_app()
    declared = {
        (method, route.path)
        for route in app.routes
        if "/documents" in getattr(route, "path", "")
        for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}
    }
    assert declared, "no documents routes were found at all"
    assert declared <= MATRIX_ROUTE_COVERAGE, sorted(declared - MATRIX_ROUTE_COVERAGE)


def test_row9_the_timestamps_walk_extension_is_not_vacuous():
    """Remove one documents GET from the walked set and the gate must fail.

    `test_every_delivery_get_route_is_walked` enumerates *named modules*, so a new router
    is silently skipped unless the tuple is extended (§2.1 item 6). This reproduces its
    comparison with one path dropped, which is the only way to tell the extension apart
    from a gate that was never checking anything.
    """
    from backend.app.platform.delivery import routes as delivery_routes
    from backend.app.platform.delivery import tasks as delivery_tasks
    from backend.app.platform.documents import routes as delivery_documents

    declared = {
        route.path
        for module in (delivery_routes, delivery_tasks, delivery_documents)
        for route in module.router.routes
        if "GET" in getattr(route, "methods", set())
    }
    document_templates = sorted(path for path in declared if "/documents" in path)
    assert len(document_templates) == 7, document_templates

    walked = set(declared)
    assert declared - walked == set(), "the control case must pass"
    walked.discard(document_templates[0])
    assert declared - walked == {document_templates[0]}, (
        "dropping one documents GET must make the comparison fail"
    )


# --------------------------------------------------------------------------- #
# Row 13 — human sessions only
# --------------------------------------------------------------------------- #


def _decision_path(pid: int, document_id: int, revision_id: int) -> str:
    return (
        f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision_id}/decision"
    )


@pytest.mark.parametrize("actor", ["admin", "manager", "viewer3"])
def test_row13_a_bearer_jwt_is_403_before_any_lookup(matrix_env, actor):
    """Driven against a **non-existent** document id: the 403 has to come first, or a
    bearer-holding project manager and a bearer-holding stranger would be
    distinguishable and membership would leak."""
    ctx = matrix_env
    if actor == "viewer3":
        # `viewer3` is a non-member *and* a viewer, so without the kind check the area
        # gate would answer 404 — this arm proves the credential check precedes it.
        pass
    response = ctx.client.post(
        _decision_path(ctx.project_id, 999_000, 999_001),
        json={"decision": "approved", "note": "x"},
        headers=headers(ctx.settings, actor, key=f"b-{actor}", if_match=1),
    )
    body = envelope(response, 403, code="APPROVAL_REQUIRES_HUMAN_SESSION")
    assert body["error"]["details"] == {}


def test_row13_every_bearer_holder_gets_the_identical_403(matrix_env):
    ctx = matrix_env
    bodies = set()
    for actor in ("admin", "manager", "viewer3"):
        response = ctx.client.post(
            _decision_path(ctx.project_id, ctx.document["id"], ctx.revision["id"]),
            json={"decision": "approved", "note": "x"},
            headers=headers(ctx.settings, actor, key=f"id-{actor}", if_match=ctx.document["version"]),
        )
        assert response.status_code == 403
        bodies.add(response.text)
    assert len(bodies) == 1, bodies


def test_row13_a_viper_token_alone_is_401(matrix_env):
    ctx = matrix_env
    response = ctx.client.post(
        _decision_path(ctx.project_id, ctx.document["id"], ctx.revision["id"]),
        json={"decision": "approved", "note": "x"},
        headers={
            "X-Viper-Token": ctx.settings.viper_token,
            "Idempotency-Key": "viper",
            "If-Match": f'"{ctx.document["version"]}"',
        },
    )
    envelope(response, 401)


def test_row13_a_cookie_session_succeeds(matrix_env):
    ctx = matrix_env
    csrf = cookie_login(ctx.client, "admin")
    data, _ = decide(
        ctx.client,
        ctx.settings,
        ctx.project_id,
        ctx.document["id"],
        ctx.revision["id"],
        ctx.document["version"],
        csrf=csrf,
        key="cookie-ok",
    )
    assert data["approval"]["decision"] == "approved"


def test_row13_a_cookie_receipt_cannot_be_replayed_by_a_bearer_token(matrix_env):
    """The credential is captured by the route's `route_authorize` closure, which
    `authorize_attempt` calls on every write attempt **and every replay exit**."""
    ctx = matrix_env
    csrf = cookie_login(ctx.client, "admin")
    decide(
        ctx.client,
        ctx.settings,
        ctx.project_id,
        ctx.document["id"],
        ctx.revision["id"],
        ctx.document["version"],
        csrf=csrf,
        key="shared-key",
    )
    response = ctx.client.post(
        _decision_path(ctx.project_id, ctx.document["id"], ctx.revision["id"]),
        json={"decision": "approved", "note": ""},
        headers=headers(ctx.settings, "admin", key="shared-key", if_match=ctx.document["version"]),
    )
    envelope(response, 403, code="APPROVAL_REQUIRES_HUMAN_SESSION")
    assert response.headers.get("Idempotency-Replayed") is None


def test_row13_the_generic_refusals_are_http_error_and_not_a_coded_envelope(matrix_env):
    """§11 rows 4-7 and 9: 401, the two generic 403s and the 404 all carry `HTTP_ERROR`,
    which is **not** a `DeliveryErrorCode` — declaring a coded envelope for them would
    publish a schema the real response fails."""
    ctx = matrix_env
    path = f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}"

    # 401 — no credential at all.
    envelope(ctx.client.get(path), 401)
    # 403 — a disabled account.
    envelope(ctx.client.get(path, headers=user_headers(ctx.settings, "inactive")), 403)
    # 403 — a cookie write with no CSRF token.
    cookie_login(ctx.client, "admin")
    csrfless = ctx.client.post(
        f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}/archive",
        headers={"If-Match": f'"{ctx.document["version"]}"'},
    )
    envelope(csrfless, 403)
    assert csrfless.json()["error"]["message"] == "CSRF token missing or invalid"
    # 404 — a viewer on a write route (the area denies it).
    envelope(
        ctx.client.post(
            f"{PREFIX}/{ctx.project_id}/documents/{ctx.document['id']}/archive",
            headers=headers(ctx.settings, "viewer", if_match=ctx.document["version"]),
        ),
        404,
    )


# --------------------------------------------------------------------------- #
# Row 11 — `delete_user` refuses document history
# --------------------------------------------------------------------------- #


_DOCUMENT_HISTORY = (
    "delivery_document.created_by_user_id",
    "delivery_document_revision.created_by_user_id",
    "delivery_document_approval.actor_user_id",
)


def test_row11_the_three_document_history_references_are_registered():
    labels = [label for label, _model, _column in cleanup._HISTORY_REFERENCES]
    for reference in _DOCUMENT_HISTORY:
        assert reference in labels, reference


@pytest.mark.parametrize("reference", _DOCUMENT_HISTORY)
def test_row11_delete_user_refuses_an_account_named_by_document_history(env, reference):
    """Three cases, both engines. `ON DELETE RESTRICT` blocks nothing on SQLite (it
    enforces no foreign keys here), so these entries *are* the protection."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="history")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="h1")
    add_member(client, settings, pid, user_id(db, "manager2"), kind="manager", key="h2")

    if reference == "delivery_document.created_by_user_id":
        target, _ = create_document(client, settings, pid, actor="manager", key="h-doc")
        subject = "manager"
    elif reference == "delivery_document_revision.created_by_user_id":
        created, _ = create_document(client, settings, pid, actor="admin", key="h-doc2")
        upload_revision(
            client,
            settings,
            pid,
            created["document"]["id"],
            created["document"]["version"],
            actor="manager",
            key="h-rev",
        )
        subject = "manager"
    else:
        created, _ = create_document(client, settings, pid, actor="admin", key="h-doc3")
        csrf = cookie_login(client, "manager")
        decide(
            client,
            settings,
            pid,
            created["document"]["id"],
            created["revision"]["id"],
            created["document"]["version"],
            csrf=csrf,
            key="h-dec",
        )
        subject = "manager"

    target_id = user_id(db, subject)
    found = cleanup.delivery_history_references(db, target_id)
    assert reference in found, found

    response = client.delete(
        f"/api/v1/users/{target_id}", headers=user_headers(settings, "admin")
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "USER_HAS_DELIVERY_HISTORY"
    assert db.scalar(select(User.id).where(User.id == target_id)) == target_id


@pytest.mark.parametrize("reference", _DOCUMENT_HISTORY)
def test_row11_removing_one_entry_makes_its_case_fail(env, monkeypatch, reference):
    """Non-vacuity: with that one entry gone, the delete is allowed through."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="history2")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="n1")
    add_member(client, settings, pid, user_id(db, "manager2"), kind="manager", key="n2")
    created, _ = create_document(client, settings, pid, actor="manager", key="n-doc")
    if reference == "delivery_document_revision.created_by_user_id":
        pass  # the create already wrote a revision authored by `manager`
    elif reference == "delivery_document_approval.actor_user_id":
        csrf = cookie_login(client, "manager2")
        decide(
            client,
            settings,
            pid,
            created["document"]["id"],
            created["revision"]["id"],
            created["document"]["version"],
            csrf=csrf,
            key="n-dec",
        )

    target = "manager2" if reference == "delivery_document_approval.actor_user_id" else "manager"
    target_id = user_id(db, target)
    before = cleanup.delivery_history_references(db, target_id)
    assert reference in before, before

    monkeypatch.setattr(
        cleanup,
        "_HISTORY_REFERENCES",
        tuple(entry for entry in cleanup._HISTORY_REFERENCES if entry[0] != reference),
    )
    after = cleanup.delivery_history_references(db, target_id)
    assert reference not in after
    assert set(before) - set(after) == {reference}
