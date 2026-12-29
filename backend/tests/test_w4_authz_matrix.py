"""The §4.3 role × action × object matrix, as one table asserted cell by cell.

`MATRIX` below is the single source: every cell is one parametrized test case, and
`docs/authz-matrix.md` mirrors the table this module renders — a test asserts the
doc contains it verbatim, so the doc cannot drift from the enforced behaviour.

Every refusal concerning an object the actor cannot see is the generic 404. The only
two deliberate exceptions are `409 SELF_ACCEPTANCE_FORBIDDEN` and
`422 FIELD_NOT_PERMITTED`, both of which fire only on an object the actor can already
read, so neither discloses existence.
"""

from dataclasses import dataclass, field
from typing import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.models import User
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    headers,
    make_project,
    make_task,
    user_id,
)
from backend.tests.conftest import PASSWORD_HASH
from backend.tests.test_w5_icon_routes import ICON_PNG

# Column order is the plan's, left to right.
PROFILES = (
    ("admin", "Global Admin"),
    ("pm_assigned", "PM (assigned)"),
    ("pm_as_member", "PM (as member)"),
    ("pm_other", "PM (other)"),
    ("user_assignee", "User (assignee)"),
    ("user_member", "User (member)"),
    ("user_nonmember", "User (non-member)"),
)

#: Which synthetic account plays each column.
ACTORS = {
    "admin": "admin",
    "pm_assigned": "manager",       # `manager` account holding kind='manager'
    "pm_as_member": "manager2",     # `manager` account holding kind='member'
    "pm_other": "manager3",         # `manager` account with no membership
    "user_assignee": "viewer",      # `viewer` member, task assigned to them
    "user_member": "viewer2",       # `viewer` member, task not theirs
    "user_nonmember": "viewer3",    # `viewer` with no membership
}

ALLOW = "allow"
NOT_FOUND = "404"
SELF_ACCEPT = "409:SELF_ACCEPTANCE_FORBIDDEN"
FIELD_DENIED = "422:FIELD_NOT_PERMITTED"


@dataclass
class Ctx:
    client: TestClient
    db: Session
    settings: Settings
    project: dict
    milestone: dict
    task: dict
    members: dict
    counter: list = field(default_factory=list)

    def key(self, actor: str) -> str:
        """A fresh Idempotency-Key per call: a create must not replay another case's."""
        self.counter.append(actor)
        return f"{actor}-{len(self.counter)}"


@dataclass
class Action:
    """One matrix row: how to invoke it, and what each column must get back."""

    label: str
    call: Callable[[Ctx, str], object]
    expected: dict


def _h(ctx: Ctx, actor: str, **kwargs):
    return headers(ctx.settings, actor, **kwargs)


def _task_action(ctx: Ctx, actor: str, action: str, body: dict):
    return ctx.client.post(
        f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}/{action}",
        json=body,
        headers=_h(ctx, actor, if_match=ctx.task["version"]),
    )


def _fresh_member(ctx: Ctx) -> dict:
    """A removable membership created as admin, so the case under test is the delete."""
    return add_member(
        ctx.client, ctx.settings, ctx.project["id"], user_id(ctx.db, "admin2"),
        actor="admin", key=ctx.key("setup"),
    )


def _fresh_milestone(ctx: Ctx) -> dict:
    return data_of(
        ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/milestones",
            json={"title": f"Target {len(ctx.counter)}"},
            headers=_h(ctx, "admin", key=ctx.key("setup")),
        ),
        201,
    )


def _fresh_repo_link(ctx: Ctx) -> dict:
    """A link created as admin, so the case under test is the delete, not the create."""
    return data_of(
        ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/repo-link",
            json={"provider": "github", "provider_repo_id": f"R-{len(ctx.counter)}"},
            headers=_h(ctx, "admin", key=ctx.key("setup")),
        ),
        201,
    )


def _project_version(ctx: Ctx) -> int:
    """The project's live `version`, read as admin: the icon routes take `If-Match` on
    the project, and the setup upload above bumps it."""
    return data_of(
        ctx.client.get(f"{PREFIX}/{ctx.project['id']}", headers=_h(ctx, "admin")), 200
    )["version"]


def _fresh_icon(ctx: Ctx) -> None:
    """An icon uploaded as admin, so the case under test is the delete or the read."""
    response = ctx.client.put(
        f"{PREFIX}/{ctx.project['id']}/icon",
        content=ICON_PNG,
        headers={
            **_h(ctx, "admin", key=ctx.key("setup"), if_match=_project_version(ctx)),
            "Content-Type": "image/png",
        },
    )
    assert response.status_code == 200, response.text


def _submitted_task(ctx: Ctx) -> dict:
    """The fixture task moved to `in_review`, submitted by the *assignee*.

    Submitted by `viewer` so that no column is the submitter except where the matrix
    says so; self-acceptance has its own test below.
    """
    # The fixture leaves the task `in_progress`, which is the only state submit accepts.
    submitted = data_of(
        ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}/submit",
            json={},
            headers=_h(ctx, "viewer", if_match=ctx.task["version"]),
        ),
        200,
    )
    ctx.task = submitted
    return submitted


def _committed_task(ctx: Ctx) -> dict:
    committed = data_of(
        ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}/commit",
            json={},
            headers=_h(ctx, "admin", if_match=ctx.task["version"]),
        ),
        200,
    )
    ctx.task = committed
    return committed


MANAGERIAL = {
    "admin": ALLOW,
    "pm_assigned": ALLOW,
    "pm_as_member": NOT_FOUND,
    "pm_other": NOT_FOUND,
    "user_assignee": NOT_FOUND,
    "user_member": NOT_FOUND,
    "user_nonmember": NOT_FOUND,
}
READABLE = {
    "admin": ALLOW,
    "pm_assigned": ALLOW,
    "pm_as_member": ALLOW,
    "pm_other": NOT_FOUND,
    "user_assignee": ALLOW,
    "user_member": ALLOW,
    "user_nonmember": NOT_FOUND,
}

MATRIX = (
    Action(
        "project.create",
        lambda ctx, actor: ctx.client.post(
            PREFIX,
            json={"slug": f"new-{actor}", "name": "New"},
            headers=_h(ctx, actor, key=ctx.key(actor)),
        ),
        {
            "admin": ALLOW, "pm_assigned": ALLOW, "pm_as_member": ALLOW, "pm_other": ALLOW,
            "user_assignee": NOT_FOUND, "user_member": NOT_FOUND, "user_nonmember": NOT_FOUND,
        },
    ),
    Action(
        "project.read",
        lambda ctx, actor: ctx.client.get(f"{PREFIX}/{ctx.project['id']}", headers=_h(ctx, actor)),
        READABLE,
    ),
    Action(
        "project.update",
        lambda ctx, actor: ctx.client.patch(
            f"{PREFIX}/{ctx.project['id']}",
            json={"name": "Renamed"},
            headers=_h(ctx, actor, if_match=ctx.project["version"]),
        ),
        MANAGERIAL,
    ),
    Action(
        "member.add",
        lambda ctx, actor: ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/members",
            json={"user_id": user_id(ctx.db, "admin2")},
            headers=_h(ctx, actor, key=ctx.key(actor)),
        ),
        MANAGERIAL,
    ),
    Action(
        "member.update",
        lambda ctx, actor: ctx.client.patch(
            f"{PREFIX}/{ctx.project['id']}/members/{_fresh_member(ctx)['id']}",
            json={"kind": "manager"},
            headers=_h(ctx, actor, if_match=1),
        ),
        MANAGERIAL,
    ),
    Action(
        "member.remove",
        lambda ctx, actor: ctx.client.delete(
            f"{PREFIX}/{ctx.project['id']}/members/{_fresh_member(ctx)['id']}",
            headers=_h(ctx, actor, if_match=1),
        ),
        MANAGERIAL,
    ),
    Action(
        "member.list",
        lambda ctx, actor: ctx.client.get(f"{PREFIX}/{ctx.project['id']}/members", headers=_h(ctx, actor)),
        READABLE,
    ),
    Action(
        # A read gated like a write, and the only one: it enumerates accounts that are
        # *not* members, which is an account-directory read the platform otherwise
        # reserves to `admin`. Its cells are therefore `member.add`'s, not
        # `member.list`'s — a project `member` gets the generic 404.
        "member.candidates",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project['id']}/member-candidates", headers=_h(ctx, actor)
        ),
        MANAGERIAL,
    ),
    Action(
        "milestone.create",
        lambda ctx, actor: ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/milestones",
            json={"title": f"M-{actor}"},
            headers=_h(ctx, actor, key=ctx.key(actor)),
        ),
        MANAGERIAL,
    ),
    Action(
        "milestone.update",
        lambda ctx, actor: ctx.client.patch(
            f"{PREFIX}/{ctx.project['id']}/milestones/{ctx.milestone['id']}",
            json={"title": f"Renamed-{actor}"},
            headers=_h(ctx, actor, if_match=ctx.milestone["version"]),
        ),
        MANAGERIAL,
    ),
    Action(
        "milestone.delete",
        lambda ctx, actor: ctx.client.delete(
            f"{PREFIX}/{ctx.project['id']}/milestones/{_fresh_milestone(ctx)['id']}",
            headers=_h(ctx, actor, if_match=1),
        ),
        MANAGERIAL,
    ),
    Action(
        "milestone.list",
        lambda ctx, actor: ctx.client.get(f"{PREFIX}/{ctx.project['id']}/milestones", headers=_h(ctx, actor)),
        READABLE,
    ),
    Action(
        "task.create",
        lambda ctx, actor: ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/tasks",
            json={"title": f"T-{actor}", "weight": 1},
            headers=_h(ctx, actor, key=ctx.key(actor)),
        ),
        MANAGERIAL,
    ),
    Action(
        "task.read",
        lambda ctx, actor: ctx.client.get(
            f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}", headers=_h(ctx, actor)
        ),
        READABLE,
    ),
    Action(
        "task.list",
        lambda ctx, actor: ctx.client.get(f"{PREFIX}/{ctx.project['id']}/tasks", headers=_h(ctx, actor)),
        READABLE,
    ),
    Action(
        "task.update — manager-only fields",
        lambda ctx, actor: ctx.client.patch(
            f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}",
            json={"title": f"Renamed-{actor}"},
            headers=_h(ctx, actor, if_match=ctx.task["version"]),
        ),
        {**MANAGERIAL, "user_assignee": FIELD_DENIED},
    ),
    Action(
        "task.update — assignee-limited fields",
        lambda ctx, actor: ctx.client.patch(
            f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}",
            json={"description": f"Note from {actor}"},
            headers=_h(ctx, actor, if_match=ctx.task["version"]),
        ),
        {**MANAGERIAL, "user_assignee": ALLOW},
    ),
    Action(
        "task.submit",
        lambda ctx, actor: _task_action(
            ctx, actor, "submit", {"note": ""}
        ),
        # The fixture task is `in_progress`, so a permitted actor genuinely submits it.
        {**MANAGERIAL, "user_assignee": ALLOW},
    ),
    Action(
        "task.accept",
        lambda ctx, actor: (_submitted_task(ctx), _task_action(ctx, actor, "accept", {"note": ""}))[1],
        MANAGERIAL,
    ),
    Action(
        "task.reopen",
        lambda ctx, actor: (_submitted_task(ctx), _task_action(ctx, actor, "reopen", {"reason": "redo"}))[1],
        MANAGERIAL,
    ),
    Action(
        "scope.commit",
        lambda ctx, actor: _task_action(ctx, actor, "commit", {}),
        MANAGERIAL,
    ),
    Action(
        "scope.uncommit",
        lambda ctx, actor: (_committed_task(ctx), _task_action(ctx, actor, "uncommit", {"reason": "descope"}))[1],
        MANAGERIAL,
    ),
    Action(
        "scope.weight_change",
        lambda ctx, actor: ctx.client.patch(
            f"{PREFIX}/{ctx.project['id']}/tasks/{ctx.task['id']}",
            json={"weight": 7},
            headers=_h(ctx, actor, if_match=ctx.task["version"]),
        ),
        {**MANAGERIAL, "user_assignee": FIELD_DENIED},
    ),
    Action(
        "scope.baseline_set",
        lambda ctx, actor: ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/scope/baseline",
            json={},
            headers=_h(ctx, actor, key=ctx.key(actor), if_match=ctx.project["version"]),
        ),
        MANAGERIAL,
    ),
    Action(
        "repo_link.create",
        lambda ctx, actor: ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/repo-link",
            json={"provider": "github", "provider_repo_id": f"R-{actor}"},
            headers=_h(ctx, actor, key=ctx.key(actor)),
        ),
        MANAGERIAL,
    ),
    Action(
        "repo_link.delete",
        # The link id is part of the path, so each case deletes the link it just made.
        lambda ctx, actor: ctx.client.delete(
            f"{PREFIX}/{ctx.project['id']}/repo-link/{_fresh_repo_link(ctx)['id']}",
            headers=_h(ctx, actor, if_match=1),
        ),
        MANAGERIAL,
    ),
    Action(
        "icon.upload",
        # Raw image bytes, not a JSON body. Every column sends an oversized-for-nobody
        # 40x24 PNG against the project's live version, so only authority decides.
        lambda ctx, actor: ctx.client.put(
            f"{PREFIX}/{ctx.project['id']}/icon",
            content=ICON_PNG,
            headers={
                **_h(ctx, actor, key=ctx.key(actor), if_match=_project_version(ctx)),
                "Content-Type": "image/png",
            },
        ),
        MANAGERIAL,
    ),
    Action(
        "icon.delete",
        # Each case deletes an icon uploaded by admin, against the version that upload
        # left behind: the icon's `If-Match` is the project's.
        lambda ctx, actor: (
            _fresh_icon(ctx),
            ctx.client.delete(
                f"{PREFIX}/{ctx.project['id']}/icon",
                headers=_h(ctx, actor, if_match=_project_version(ctx)),
            ),
        )[1],
        MANAGERIAL,
    ),
    Action(
        "icon.read",
        # Serving is a read: authority `none` and "no icon" are the same generic 404, so
        # the icon has to exist for the allowed columns to be distinguishable at all.
        lambda ctx, actor: (
            _fresh_icon(ctx),
            ctx.client.get(f"{PREFIX}/{ctx.project['id']}/icon", headers=_h(ctx, actor)),
        )[1],
        READABLE,
    ),
    Action(
        "project.list",
        lambda ctx, actor: ctx.client.get(PREFIX, headers=_h(ctx, actor)),
        # Always 200: a non-member simply sees an empty list, which is how "you cannot
        # tell it exists" is expressed for a collection.
        dict.fromkeys(ACTORS, ALLOW),
    ),
    Action(
        "progress.read",
        lambda ctx, actor: ctx.client.get(f"{PREFIX}/{ctx.project['id']}/progress", headers=_h(ctx, actor)),
        READABLE,
    ),
    Action(
        "activity.read",
        lambda ctx, actor: ctx.client.get(f"{PREFIX}/{ctx.project['id']}/activity", headers=_h(ctx, actor)),
        READABLE,
    ),
)

#: Every route the matrix must touch, as `(method, path_template)`.
MATRIX_ROUTE_COVERAGE = {
    ("POST", f"{PREFIX}"),
    ("GET", f"{PREFIX}"),
    ("GET", PREFIX + "/{project_id}"),
    ("PATCH", PREFIX + "/{project_id}"),
    ("GET", PREFIX + "/{project_id}/members"),
    ("GET", PREFIX + "/{project_id}/member-candidates"),
    ("POST", PREFIX + "/{project_id}/members"),
    ("PATCH", PREFIX + "/{project_id}/members/{member_id}"),
    ("DELETE", PREFIX + "/{project_id}/members/{member_id}"),
    ("GET", PREFIX + "/{project_id}/milestones"),
    ("POST", PREFIX + "/{project_id}/milestones"),
    ("PATCH", PREFIX + "/{project_id}/milestones/{milestone_id}"),
    ("DELETE", PREFIX + "/{project_id}/milestones/{milestone_id}"),
    ("GET", PREFIX + "/{project_id}/tasks"),
    ("POST", PREFIX + "/{project_id}/tasks"),
    ("GET", PREFIX + "/{project_id}/tasks/{task_id}"),
    ("PATCH", PREFIX + "/{project_id}/tasks/{task_id}"),
    ("POST", PREFIX + "/{project_id}/tasks/{task_id}/submit"),
    ("POST", PREFIX + "/{project_id}/tasks/{task_id}/accept"),
    ("POST", PREFIX + "/{project_id}/tasks/{task_id}/reopen"),
    ("POST", PREFIX + "/{project_id}/tasks/{task_id}/commit"),
    ("POST", PREFIX + "/{project_id}/tasks/{task_id}/uncommit"),
    ("POST", PREFIX + "/{project_id}/scope/baseline"),
    ("POST", PREFIX + "/{project_id}/repo-link"),
    ("DELETE", PREFIX + "/{project_id}/repo-link/{repo_link_id}"),
    ("PUT", PREFIX + "/{project_id}/icon"),
    ("DELETE", PREFIX + "/{project_id}/icon"),
    ("GET", PREFIX + "/{project_id}/icon"),
    ("GET", PREFIX + "/{project_id}/progress"),
    ("GET", PREFIX + "/{project_id}/activity"),
    # W6 documents. Their cells live in a *separate* matrix
    # (`backend/tests/test_w6_authz.py`) with its own mirror test, because the table
    # above is rendered from `MATRIX` and pinned verbatim in `docs/authz-matrix.md`;
    # they are listed here because this gate walks `app.routes` and fails closed.
    ("GET", PREFIX + "/{project_id}/documents"),
    ("POST", PREFIX + "/{project_id}/documents"),
    ("GET", PREFIX + "/{project_id}/documents/export"),
    ("GET", PREFIX + "/{project_id}/documents/{document_id}"),
    ("GET", PREFIX + "/{project_id}/documents/{document_id}/export"),
    ("PUT", PREFIX + "/{project_id}/documents/{document_id}/revisions"),
    ("GET", PREFIX + "/{project_id}/documents/{document_id}/revisions"),
    ("GET", PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}"),
    ("GET", PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}/content"),
    ("POST", PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}/decision"),
    ("POST", PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}/restore"),
    ("POST", PREFIX + "/{project_id}/documents/{document_id}/archive"),
    ("POST", PREFIX + "/{project_id}/documents/{document_id}/unarchive"),
}


def render_matrix_table() -> str:
    """The §4.3 table as markdown — `docs/authz-matrix.md` mirrors this verbatim."""
    header = "| Action | " + " | ".join(label for _, label in PROFILES) + " |"
    divider = "|---" * (len(PROFILES) + 1) + "|"
    rows = [
        "| `" + action.label + "` | "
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
    """One project carrying every column's relationship to it, plus a milestone, a
    repo link and a task assigned to `viewer` and left `in_progress`."""
    client, db, settings = env
    # `manager3` and `viewer3` exist only here: the shared account set has no
    # unassigned manager or unassigned viewer, and those are two whole columns.
    db.add_all([
        User(username="manager3", display_name="Manager3", role="manager", password_hash=PASSWORD_HASH),
        User(username="viewer3", display_name="Viewer3", role="viewer", password_hash=PASSWORD_HASH),
    ])
    db.commit()

    project = make_project(client, settings, "admin")
    pid = project["id"]
    members = {
        "pm_assigned": add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="mx1"),
        "pm_as_member": add_member(client, settings, pid, user_id(db, "manager2"), key="mx2"),
        "user_assignee": add_member(client, settings, pid, user_id(db, "viewer"), key="mx3"),
        "user_member": add_member(client, settings, pid, user_id(db, "viewer2"), key="mx4"),
    }
    milestone = data_of(
        client.post(f"{PREFIX}/{pid}/milestones", json={"title": "M0"}, headers=_h_raw(settings, "admin", "mx5")),
        201,
    )
    # Deliberately *not* linked: `repo_link.create` needs a free project, and
    # `repo_link.delete` creates its own target through `_fresh_repo_link`.
    task = make_task(client, settings, pid, weight=3, assignee=user_id(db, "viewer"), key="mx7")
    # Left `in_progress` so `task.submit` is a real edge for the permitted columns.
    task = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"status": "in_progress"},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )
    project = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    return Ctx(
        client=client, db=db, settings=settings, project=project,
        milestone=milestone, task=task, members=members,
    )


def _h_raw(settings, actor, key):
    return headers(settings, actor, key=key)


@pytest.mark.parametrize(
    ("action", "profile"),
    [(action, profile) for action in MATRIX for profile, _ in PROFILES],
    ids=[f"{action.label}-{profile}" for action in MATRIX for profile, _ in PROFILES],
)
def test_authz_matrix_cell(matrix_env, action, profile):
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
        # Every existence-style refusal is the same indistinguishable response.
        assert body["error"]["message"] == "Not found"


def test_every_delivery_route_is_covered_by_the_matrix():
    """A new route must either appear in the matrix or be deliberately listed here."""
    app = create_app()
    routes = {
        (method, route.path)
        for route in app.routes
        if getattr(route, "path", "").startswith(PREFIX)
        for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}
    }
    assert routes == MATRIX_ROUTE_COVERAGE, {
        "uncovered": sorted(routes - MATRIX_ROUTE_COVERAGE),
        "stale": sorted(MATRIX_ROUTE_COVERAGE - routes),
    }


def test_the_doc_mirrors_this_table_verbatim():
    from pathlib import Path

    doc = Path(__file__).resolve().parents[2] / "docs" / "authz-matrix.md"
    assert doc.exists(), "docs/authz-matrix.md is the mirror of MATRIX and must exist"
    assert render_matrix_table() in doc.read_text(), (
        "docs/authz-matrix.md has drifted from MATRIX; regenerate the table from "
        "`render_matrix_table()`"
    )


def test_a_viper_token_alone_is_401_on_every_delivery_route(matrix_env):
    """Rule 1: the allowlist confines `X-Viper-Token` to `/api/v1/viper/*`, so a
    request presenting only it carries no platform credential and never reaches
    authorization — no service or machine caller can accept."""
    ctx = matrix_env
    token = {"X-Viper-Token": ctx.settings.viper_token}
    pid = ctx.project["id"]
    for method, path in sorted(MATRIX_ROUTE_COVERAGE):
        concrete = (
            path.replace("{project_id}", str(pid))
            .replace("{task_id}", str(ctx.task["id"]))
            .replace("{milestone_id}", str(ctx.milestone["id"]))
            .replace("{member_id}", str(ctx.members["user_member"]["id"]))
        )
        response = ctx.client.request(method, concrete, json={}, headers=token)
        assert response.status_code == 401, (method, concrete, response.text)


def test_self_acceptance_is_409_for_every_accepting_role(matrix_env):
    """Rule 2: the actor submitted it, so they demonstrably can see it — hiding it
    would be theatre. The only other non-404 refusal is `FIELD_NOT_PERMITTED`."""
    ctx = matrix_env
    for actor in ("admin", "manager"):
        task = make_task(
            ctx.client, ctx.settings, ctx.project["id"], title=f"Self-{actor}",
            assignee=user_id(ctx.db, "viewer"), key=f"self-{actor}",
        )
        moved = data_of(
            ctx.client.patch(
                f"{PREFIX}/{ctx.project['id']}/tasks/{task['id']}",
                json={"status": "in_progress"},
                headers=headers(ctx.settings, "admin", if_match=task["version"]),
            ),
            200,
        )
        submitted = data_of(
            ctx.client.post(
                f"{PREFIX}/{ctx.project['id']}/tasks/{task['id']}/submit",
                json={},
                headers=headers(ctx.settings, actor, if_match=moved["version"]),
            ),
            200,
        )
        response = ctx.client.post(
            f"{PREFIX}/{ctx.project['id']}/tasks/{task['id']}/accept",
            json={},
            headers=headers(ctx.settings, actor, if_match=submitted["version"]),
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "SELF_ACCEPTANCE_FORBIDDEN"


def test_a_stale_manager_row_on_a_viewer_account_has_member_authority_only(matrix_env):
    """Rule 6: membership and account role are independent in both directions."""
    from backend.app.models import DeliveryProjectMember

    ctx = matrix_env
    row = ctx.db.get(DeliveryProjectMember, ctx.members["user_assignee"]["id"])
    row.kind = "manager"  # the write-time check refuses this; authorization ignores it
    ctx.db.commit()
    detail = data_of(
        ctx.client.get(f"{PREFIX}/{ctx.project['id']}", headers=headers(ctx.settings, "viewer")), 200
    )
    assert detail["my_authority"] == "member"
    denied = ctx.client.patch(
        f"{PREFIX}/{ctx.project['id']}",
        json={"name": "No"},
        headers=headers(ctx.settings, "viewer", if_match=detail["version"]),
    )
    assert denied.status_code == 404, denied.text
