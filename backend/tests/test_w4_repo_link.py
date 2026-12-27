"""One repo to one project, keyed on the provider's immutable id (§2.7)."""

from sqlalchemy import select

from backend.app.models import AuditLog, DeliveryRepoLink
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    data_of,
    env as env,
    envelope,
    headers,
    make_project,
)


def link(client, settings, pid, repo_id, *, key, name=None, actor="admin"):
    return client.post(
        f"{PREFIX}/{pid}/repo-link",
        json={"provider": "github", "provider_repo_id": repo_id, "provider_repo_name": name},
        headers=headers(settings, actor, key=key),
    )


def test_one_repo_reserves_one_project_and_shows_up_on_the_project_read(env):
    client, db, settings = env
    pid = make_project(client, settings, "admin")["id"]
    created = data_of(link(client, settings, pid, "R_node_1", key="r1", name="org/repo"), 201)
    assert created["provider"] == "github" and created["provider_repo_id"] == "R_node_1"
    detail = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    assert detail["repo_link"]["provider_repo_id"] == "R_node_1"
    row = db.scalar(select(DeliveryRepoLink))
    assert row.reserved_by_user_id is not None


def test_a_second_link_on_one_project_is_refused(env):
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    data_of(link(client, settings, pid, "R_node_1", key="r1"), 201)
    envelope(link(client, settings, pid, "R_node_2", key="r2"), 409, code="PROJECT_ALREADY_LINKED")


def test_a_second_project_cannot_reserve_the_same_repo(env):
    client, _, settings = env
    first = make_project(client, settings, "admin", slug="alpha")["id"]
    second = make_project(client, settings, "admin", slug="beta")["id"]
    data_of(link(client, settings, first, "R_node_1", key="r1"), 201)
    envelope(link(client, settings, second, "R_node_1", key="r2"), 409, code="REPO_ALREADY_LINKED")


def test_renaming_the_repo_does_not_affect_the_key(env):
    """`provider_repo_name` is display only and may go stale; the id is the key."""
    client, _, settings = env
    first = make_project(client, settings, "admin", slug="alpha")["id"]
    second = make_project(client, settings, "admin", slug="beta")["id"]
    data_of(link(client, settings, first, "R_node_1", key="r1", name="org/old-name"), 201)
    # A different display name for the same immutable id is still the same repo.
    envelope(
        link(client, settings, second, "R_node_1", key="r2", name="org/new-name"),
        409,
        code="REPO_ALREADY_LINKED",
    )
    # A different id under the same display name is a different repo.
    data_of(link(client, settings, second, "R_node_2", key="r3", name="org/old-name"), 201)


def test_delete_then_re_reserve_works_and_both_events_are_audited(env):
    client, db, settings = env
    pid = make_project(client, settings, "admin")["id"]
    created = data_of(link(client, settings, pid, "R_node_1", key="r1"), 201)
    deleted = client.delete(
        f"{PREFIX}/{pid}/repo-link/{created['id']}",
        headers=headers(settings, "admin", if_match=created["version"]),
    )
    assert envelope(deleted, 200)["data"] == {"deleted": True}
    # Re-pointing a project is DELETE then POST, which leaves a trail of both.
    data_of(link(client, settings, pid, "R_node_2", key="r2"), 201)
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("delivery.repo_link.%"))).all()
    assert actions == [
        "delivery.repo_link.created", "delivery.repo_link.deleted", "delivery.repo_link.created"
    ]


def test_deleting_a_link_requires_if_match_and_404s_when_there_is_none(env):
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    envelope(
        client.delete(f"{PREFIX}/{pid}/repo-link/1", headers=headers(settings, "admin")),
        428,
        code="IF_MATCH_REQUIRED",
    )
    envelope(
        client.delete(f"{PREFIX}/{pid}/repo-link/1", headers=headers(settings, "admin", if_match=1)),
        404,
    )


def test_an_unknown_provider_is_422(env):
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    response = client.post(
        f"{PREFIX}/{pid}/repo-link",
        json={"provider": "gitlab", "provider_repo_id": "1"},
        headers=headers(settings, "admin", key="r1"),
    )
    envelope(response, 422, code="VALIDATION_ERROR")
