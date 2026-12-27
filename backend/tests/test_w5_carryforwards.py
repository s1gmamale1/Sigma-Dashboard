"""One regression per W5 carry-forward from Raphael's W4 gate.

Every test here runs on **both engines** through the shared `db_engine` fixture that
`_w4_helpers.env` is built on: SQLite by default, PostgreSQL 17 when
`SIGMA_TEST_PG_URL` is set. Nothing in this file is engine-specific, which is the
point — three of the five findings below were reported as reproducing on both.

Findings pinned here:

1. A stale `DELETE .../repo-link` released a *replacement* reservation.
2. `POST /scope/baseline` refused a weight-only scope change as `BASELINE_UNCHANGED`.
3. A manager removed from the project they created could still replay the create.
4. An out-of-range path id was a 500 on PostgreSQL instead of the generic 404.
5. The delivery writes had no author-side cookie + `X-CSRF-Token` coverage.
"""

import os

from sqlalchemy import delete, select

from backend.app.models import (
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryRepoLink,
)
from backend.app.platform.delivery import concurrency
from backend.app.platform.ids import MAX_PLATFORM_ID, parsed_path_id, path_id_in_range
from backend.app.platform.sessions import CSRF_HEADER
from backend.tests.conftest import cookie_login
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    headers,
    make_project,
    make_task,
    patch_task,
    task_action,
    user_id,
)


def test_the_engine_under_test_is_the_one_the_run_asked_for(env):
    """Self-proving: `db_engine` falls back to SQLite silently when `SIGMA_TEST_PG_URL`
    is unset, so a run that claims PostgreSQL has to show it. Identical pass counts on
    the two runs are not evidence on their own — this assertion is."""
    _, db, _ = env
    dialect = db.get_bind().dialect.name
    expected = "postgresql" if os.environ.get("SIGMA_TEST_PG_URL") else "sqlite"
    assert dialect == expected, f"asked for {expected}, ran on {dialect}"


def _link(client, settings, pid, repo_id, *, key, actor="admin"):
    return data_of(
        client.post(
            f"{PREFIX}/{pid}/repo-link",
            json={"provider": "github", "provider_repo_id": repo_id},
            headers=headers(settings, actor, key=key),
        ),
        201,
    )


# --------------------------------------------------------------------------- #
# 1. A stale repo-link delete must not release the replacement reservation.
# --------------------------------------------------------------------------- #


def test_a_stale_repo_link_delete_is_404_and_leaves_the_replacement_alone(env):
    """The named regression: create A, delete A, create B, then retry A's delete.

    Both links are `version=1` — that is not a bug, each is a fresh row — so resolving
    the link by project alone made the retry hit B and release somebody else's
    reservation. With the link id in the path the retry is a lookup miss.
    """
    client, db, settings = env
    pid = make_project(client, settings, "admin")["id"]

    link_a = _link(client, settings, pid, "R_a", key="r-a")
    deleted = client.delete(
        f"{PREFIX}/{pid}/repo-link/{link_a['id']}",
        headers=headers(settings, "admin", if_match=link_a["version"]),
    )
    assert envelope(deleted, 200)["data"] == {"deleted": True}

    link_b = _link(client, settings, pid, "R_b", key="r-b")
    assert link_b["version"] == link_a["version"] == 1, "the stale version still matches B"
    # **The same on both engines now.** SQLite used to hand the freed rowid straight to B,
    # so A's id *was* B's id and this route had nothing left to tell apart. That was the
    # separate id-reuse finding, closed in W5 by `sqlite_autoincrement=True` on every
    # delivery table (`SQLITE_AUTOINCREMENT` in `models.py`), and with ids never reused
    # the strict assertion below is the only branch there is.
    assert link_b["id"] != link_a["id"], "a freed id was reused, so a stale delete is blind"

    retry = client.delete(
        f"{PREFIX}/{pid}/repo-link/{link_a['id']}",
        headers=headers(settings, "admin", if_match=link_a["version"]),
    )
    db.expire_all()
    envelope(retry, 404)
    surviving = db.scalars(select(DeliveryRepoLink)).all()
    assert [(row.id, row.provider_repo_id) for row in surviving] == [(link_b["id"], "R_b")]
    detail = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    assert detail["repo_link"]["provider_repo_id"] == "R_b"


def test_a_stale_repo_link_delete_cannot_reach_a_replacement_on_either_engine(env):
    """The same regression with the freed id *occupied*, so it holds on SQLite today.

    A is created and deleted, a link on another project takes the id SQLite would
    otherwise recycle, and B is then a genuinely new id on both engines. A's stale
    delete now has to miss on both.
    """
    client, db, settings = env
    mine = make_project(client, settings, "admin", slug="alpha")["id"]
    theirs = make_project(client, settings, "admin", slug="beta")["id"]

    link_a = _link(client, settings, mine, "R_a", key="r-a")
    envelope(
        client.delete(
            f"{PREFIX}/{mine}/repo-link/{link_a['id']}",
            headers=headers(settings, "admin", if_match=link_a["version"]),
        ),
        200,
    )
    filler = _link(client, settings, theirs, "R_filler", key="r-filler")
    link_b = _link(client, settings, mine, "R_b", key="r-b")
    assert link_b["id"] != link_a["id"], "the freed id is taken, so B must be new"

    envelope(
        client.delete(
            f"{PREFIX}/{mine}/repo-link/{link_a['id']}",
            headers=headers(settings, "admin", if_match=link_a["version"]),
        ),
        404,
    )
    db.expire_all()
    assert sorted((row.id, row.provider_repo_id) for row in db.scalars(select(DeliveryRepoLink))) == \
        sorted([(filler["id"], "R_filler"), (link_b["id"], "R_b")])


def test_a_stale_milestone_delete_is_404_and_leaves_the_replacement_alone(env):
    """The same shape on the other two delete routes, because the defect was never about
    repo links: a freed id handed to the next insert makes *every* `If-Match` route blind.

    Create, delete, create again — then the stale delete of the old id must miss. Both
    rows are `version=1`, so the validator alone cannot tell them apart; only the id can.
    """
    client, db, settings = env
    pid = make_project(client, settings, "admin")["id"]

    first = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones",
            json={"title": "Phase one"},
            headers=headers(settings, "admin", key="ms-a"),
        ),
        201,
    )
    envelope(
        client.delete(
            f"{PREFIX}/{pid}/milestones/{first['id']}",
            headers=headers(settings, "admin", if_match=first["version"]),
        ),
        200,
    )
    second = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones",
            json={"title": "Phase two"},
            headers=headers(settings, "admin", key="ms-b"),
        ),
        201,
    )
    assert second["version"] == first["version"] == 1
    assert second["id"] != first["id"], "a freed id was reused, so a stale delete is blind"

    envelope(
        client.delete(
            f"{PREFIX}/{pid}/milestones/{first['id']}",
            headers=headers(settings, "admin", if_match=first["version"]),
        ),
        404,
    )
    db.expire_all()
    assert [(row.id, row.title) for row in db.scalars(select(DeliveryMilestone))] == [
        (second["id"], "Phase two")
    ]


def test_a_stale_member_delete_is_404_and_leaves_the_replacement_alone(env):
    """Membership rows are the id-reuse case with teeth: the replacement is a *different
    person*, so a blind stale delete would remove somebody who was never named."""
    client, db, settings = env
    pid = make_project(client, settings, "admin")["id"]

    first = add_member(client, settings, pid, user_id(db, "viewer"), key="m-a")
    envelope(
        client.delete(
            f"{PREFIX}/{pid}/members/{first['id']}",
            headers=headers(settings, "admin", if_match=first["version"]),
        ),
        200,
    )
    second = add_member(client, settings, pid, user_id(db, "viewer2"), key="m-b")
    assert second["version"] == first["version"] == 1
    assert second["id"] != first["id"], "a freed id was reused, so a stale delete is blind"

    envelope(
        client.delete(
            f"{PREFIX}/{pid}/members/{first['id']}",
            headers=headers(settings, "admin", if_match=first["version"]),
        ),
        404,
    )
    db.expire_all()
    surviving = db.scalars(
        select(DeliveryProjectMember).where(DeliveryProjectMember.project_id == pid)
    ).all()
    assert second["id"] in {row.id for row in surviving}
    assert user_id(db, "viewer2") in {row.user_id for row in surviving}


def test_a_repo_link_id_from_another_project_is_the_generic_404(env):
    """Containment, decided after this project's authorization: a foreign link id is
    indistinguishable from one that never existed, and the other project keeps it."""
    client, db, settings = env
    mine = make_project(client, settings, "admin", slug="alpha")["id"]
    theirs = make_project(client, settings, "admin", slug="beta")["id"]
    foreign = _link(client, settings, theirs, "R_beta", key="r-beta")

    envelope(
        client.delete(
            f"{PREFIX}/{mine}/repo-link/{foreign['id']}",
            headers=headers(settings, "admin", if_match=foreign["version"]),
        ),
        404,
    )
    db.expire_all()
    assert db.get(DeliveryRepoLink, foreign["id"]) is not None


def test_if_match_still_guards_the_link_the_caller_named(env):
    """The id did not replace the version check: a real id with a stale version is the
    412 it always was, carrying the live `current_version`."""
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    link = _link(client, settings, pid, "R_a", key="r-a")
    body = envelope(
        client.delete(
            f"{PREFIX}/{pid}/repo-link/{link['id']}",
            headers=headers(settings, "admin", if_match=link["version"] + 7),
        ),
        412,
        code="VERSION_CONFLICT",
    )
    assert body["error"]["details"]["current_version"] == link["version"]


def test_the_old_project_scoped_repo_link_delete_route_is_gone(env):
    """The replaced route is not kept as an alias: it is a 405 from the router, not a
    second way to delete a link by project."""
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    link = _link(client, settings, pid, "R_a", key="r-a")
    response = client.delete(
        f"{PREFIX}/{pid}/repo-link", headers=headers(settings, "admin", if_match=link["version"])
    )
    assert response.status_code == 405, response.text
    assert client.app.routes is not None
    paths = {route.path for route in client.app.routes if hasattr(route, "path")}
    assert f"{PREFIX}/{{project_id}}/repo-link/{{repo_link_id}}" in paths
    assert "DELETE" not in next(
        (route.methods for route in client.app.routes
         if getattr(route, "path", None) == f"{PREFIX}/{{project_id}}/repo-link"),
        set(),
    )


# --------------------------------------------------------------------------- #
# 2. A weight-only scope change is a scope change.
# --------------------------------------------------------------------------- #


def _baseline(client, settings, pid, version, *, key, status_code=201, code=None):
    response = client.post(
        f"{PREFIX}/{pid}/scope/baseline",
        json={},
        headers=headers(settings, "admin", key=key, if_match=version),
    )
    return envelope(response, status_code, code=code)


def test_a_weight_only_scope_change_takes_a_new_baseline(env):
    client, _, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    task = make_task(client, settings, pid, weight=1, title="Only", key="t1")
    committed = task_action(client, settings, pid, task, "commit")
    project = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)

    first = _baseline(client, settings, pid, project["version"], key="b1")["data"]
    assert first["baseline"]["sequence"] == 1
    assert first["baseline"]["committed_weight"] == 1
    assert first["baseline"]["task_ids"] == [committed["id"]]

    # A committed task's weight is immutable, so a re-weight is uncommit -> patch ->
    # commit. The committed set's *membership* ends up identical to baseline 1, which
    # is all the old comparison looked at — while the scope it describes has changed.
    released = task_action(client, settings, pid, committed, "uncommit", body={"reason": "Re-size"})
    reweighted = patch_task(client, settings, pid, released, {"weight": 9})
    assert reweighted["weight"] == 9
    recommitted = task_action(client, settings, pid, reweighted, "commit")
    assert recommitted["committed"] is True
    after = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)

    second = _baseline(client, settings, pid, after["version"], key="b2")["data"]
    assert second["baseline"]["sequence"] == 2
    assert second["baseline"]["committed_weight"] == 9
    assert second["baseline"]["task_ids"] == first["baseline"]["task_ids"] == [committed["id"]]


def test_an_identical_scope_is_still_baseline_unchanged(env):
    """The other half: nothing moved, so the refusal must survive the fix."""
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    task = make_task(client, settings, pid, weight=4, title="Only", key="t1")
    task_action(client, settings, pid, task, "commit")
    project = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)

    first = _baseline(client, settings, pid, project["version"], key="b1")["data"]
    after = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    body = _baseline(client, settings, pid, after["version"], key="b2", status_code=409,
                     code="BASELINE_UNCHANGED")
    assert body["error"]["details"]["sequence"] == first["baseline"]["sequence"] == 1


def _reweight(client, settings, pid, task_id, weight):
    """Uncommit, re-weight, re-commit — the only way a committed task's weight moves.

    Each step is read back, because every one of them bumps the task's version.
    """
    def read():
        return data_of(
            client.get(f"{PREFIX}/{pid}/tasks/{task_id}", headers=headers(settings, "admin")), 200
        )

    task_action(client, settings, pid, read(), "uncommit", body={"reason": "Re-size"})
    patch_task(client, settings, pid, read(), {"weight": weight})
    return task_action(client, settings, pid, read(), "commit")


def _project_version(client, settings, pid):
    return data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)["version"]


def test_offsetting_reweights_are_a_scope_change_even_at_the_same_total(env):
    """Review r1-1. `(2, 8)` -> `(3, 7)` keeps the id set *and* the total weight, so
    both of the cheap comparisons say "unchanged". The per-task weights at the baseline,
    recovered from the `weight_changed` events' `from_weight`, are what disagree."""
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    a = make_task(client, settings, pid, weight=2, title="A", key="t-a")
    b = make_task(client, settings, pid, weight=8, title="B", key="t-b")
    task_action(client, settings, pid, a, "commit")
    task_action(client, settings, pid, b, "commit")

    first = _baseline(client, settings, pid, _project_version(client, settings, pid), key="b1")["data"]
    assert first["baseline"]["committed_weight"] == 10
    assert first["baseline"]["task_ids"] == sorted([a["id"], b["id"]])

    _reweight(client, settings, pid, a["id"], 3)
    _reweight(client, settings, pid, b["id"], 7)

    second = _baseline(client, settings, pid, _project_version(client, settings, pid), key="b2")["data"]
    assert second["baseline"]["sequence"] == 2
    # Identical ids, identical total — and still a new baseline.
    assert second["baseline"]["committed_weight"] == first["baseline"]["committed_weight"] == 10
    assert second["baseline"]["task_ids"] == first["baseline"]["task_ids"]


def test_reweighting_and_restoring_the_original_weights_is_still_unchanged(env):
    """The other half, and the one a naive "any weight_changed event since the baseline"
    rule would get wrong: the *earliest* event's `from_weight` is the baseline weight, so
    a round trip back to it is correctly reported as no change at all."""
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    a = make_task(client, settings, pid, weight=2, title="A", key="t-a")
    b = make_task(client, settings, pid, weight=8, title="B", key="t-b")
    task_action(client, settings, pid, a, "commit")
    task_action(client, settings, pid, b, "commit")
    first = _baseline(client, settings, pid, _project_version(client, settings, pid), key="b1")["data"]

    # Two changes each, ending exactly where the baseline left them.
    _reweight(client, settings, pid, a["id"], 5)
    _reweight(client, settings, pid, a["id"], 2)
    _reweight(client, settings, pid, b["id"], 1)
    _reweight(client, settings, pid, b["id"], 8)

    body = _baseline(
        client, settings, pid, _project_version(client, settings, pid), key="b2",
        status_code=409, code="BASELINE_UNCHANGED",
    )
    assert body["error"]["details"]["sequence"] == first["baseline"]["sequence"] == 1


def test_a_single_task_reweighted_after_the_second_baseline_is_measured_against_it(env):
    """The marker is the *latest* `baseline_set` event, not the first: history before it
    must not leak into the comparison."""
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    a = make_task(client, settings, pid, weight=2, title="A", key="t-a")
    task_action(client, settings, pid, a, "commit")
    _baseline(client, settings, pid, _project_version(client, settings, pid), key="b1")

    _reweight(client, settings, pid, a["id"], 9)
    second = _baseline(client, settings, pid, _project_version(client, settings, pid), key="b2")["data"]
    assert second["baseline"]["sequence"] == 2 and second["baseline"]["committed_weight"] == 9

    # Nothing has moved *since baseline 2*, even though plenty moved before it.
    _baseline(
        client, settings, pid, _project_version(client, settings, pid), key="b3",
        status_code=409, code="BASELINE_UNCHANGED",
    )


# --------------------------------------------------------------------------- #
# 3. A create receipt is authorized against the project it created.
# --------------------------------------------------------------------------- #


def _drop_membership(client, db, settings, pid, username):
    """Remove `username` from `pid`, after parking a second manager so the removal is
    not refused as "the last manager"."""
    add_member(client, settings, pid, user_id(db, "admin2"), kind="manager", actor="admin",
               key=f"keep-{pid}")
    db.expire_all()
    member = db.scalar(
        select(DeliveryProjectMember).where(
            DeliveryProjectMember.project_id == pid,
            DeliveryProjectMember.user_id == user_id(db, username),
        )
    )
    assert member is not None
    envelope(
        client.delete(
            f"{PREFIX}/{pid}/members/{member.id}",
            headers=headers(settings, "admin", if_match=member.version),
        ),
        200,
    )


def test_a_removed_creator_cannot_replay_its_project_create(env):
    """Project creation is the one write with no project row to authorize against
    before the fact, so the stored receipt was handed back on the account tier alone.
    A creator since removed from that project now gets the generic 404."""
    client, db, settings = env
    body = {"slug": "owned", "name": "Owned"}
    created = data_of(
        client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-1")), 201
    )

    _drop_membership(client, db, settings, created["id"], "manager")

    replay = client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-1"))
    envelope(replay, 404)
    assert "Idempotency-Replayed" not in replay.headers
    assert str(created["id"]) not in replay.text and "owned" not in replay.text


def test_a_creator_who_is_still_a_manager_still_replays_byte_for_byte(env):
    """The control. The fix must not cost a legitimate retry its receipt."""
    client, _, settings = env
    body = {"slug": "kept", "name": "Kept"}
    first = client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-2"))
    created = data_of(first, 201)
    replay = client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-2"))
    assert replay.status_code == 201, replay.text
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json() == first.json()
    assert replay.json()["data"]["id"] == created["id"]


def test_an_admin_who_was_never_a_member_still_replays_its_own_create(env):
    """A Global Admin has `admin` authority on every project without a membership row,
    so the new check is satisfied by authority, not by membership."""
    client, _, settings = env
    body = {"slug": "adminmade", "name": "Admin Made"}
    first = client.post(PREFIX, json=body, headers=headers(settings, "admin", key="pc-3"))
    data_of(first, 201)
    replay = client.post(PREFIX, json=body, headers=headers(settings, "admin", key="pc-3"))
    assert replay.status_code == 201 and replay.json() == first.json()
    assert replay.headers["Idempotency-Replayed"] == "true"


def test_the_create_replay_gate_also_guards_the_post_lock_exit(env, monkeypatch):
    """Not just the cheap early lookup: `run_write` looks the key up again *after* the
    locks, which is the exit a concurrent duplicate actually takes. Make the first
    lookup miss, exactly as it does while a duplicate is still in flight, and the
    receipt must still be withheld."""
    client, db, settings = env
    body = {"slug": "postlock", "name": "Post Lock"}
    created = data_of(
        client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-4")), 201
    )
    _drop_membership(client, db, settings, created["id"], "manager")

    real = concurrency._read_receipt
    seen = {"calls": 0}

    def miss_once(*args, **kwargs):
        seen["calls"] += 1
        return None if seen["calls"] == 1 else real(*args, **kwargs)

    monkeypatch.setattr(concurrency, "_read_receipt", miss_once)
    replay = client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-4"))
    envelope(replay, 404)
    assert seen["calls"] >= 2, "the post-lock lookup is the one under test"
    assert "postlock" not in replay.text


def test_a_create_receipt_whose_project_is_gone_is_also_withheld(env):
    """The receipt names an id, not a live object. If the project behind it no longer
    exists, nobody has authority on it and the receipt stays withheld."""
    client, db, settings = env
    body = {"slug": "vanished", "name": "Vanished"}
    created = data_of(
        client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-6")), 201
    )
    db.expire_all()
    db.execute(delete(DeliveryProjectMember).where(DeliveryProjectMember.project_id == created["id"]))
    db.execute(delete(DeliveryProject).where(DeliveryProject.id == created["id"]))
    db.commit()
    envelope(client.post(PREFIX, json=body, headers=headers(settings, "manager", key="pc-6")), 404)


# --------------------------------------------------------------------------- #
# 4. Out-of-range path ids are the generic 404, never a 500.
# --------------------------------------------------------------------------- #

#: Past the 32-bit `Integer` every id column uses. PostgreSQL answered 500 on the cast.
OUT_OF_RANGE = (MAX_PLATFORM_ID + 1, 2**63, 10**25, -(2**31) - 1)


def test_the_range_predicate_leaves_non_numeric_and_in_range_ids_alone():
    """Unit-level, so the boundary is pinned without 2**31 HTTP requests."""
    assert path_id_in_range(str(MAX_PLATFORM_ID))
    assert path_id_in_range(str(-(2**31)))
    assert not path_id_in_range(str(MAX_PLATFORM_ID + 1))
    assert not path_id_in_range(str(-(2**31) - 1))
    # Not this guard's business: still FastAPI's 422.
    for raw in ("abc", "", "1.5", "١٢٣", "²", "1e9", " 1"):
        assert path_id_in_range(raw), raw


def test_the_guard_bounds_every_spelling_the_route_would_accept(env):
    """Review r1-2. The guard decides on the value the route would *parse*, so the
    spellings lax `int` validation also accepts — surrounding whitespace, a leading
    sign, `_` separators, a trailing `.0`, leading zeros — are bounded too. A digits-only
    check missed all five, and `" 9223372036854775808 "` reached the driver as a number.
    """
    for raw in (" 1 ", "+1", "-1", "1_000", "1.0", "0000000001", "\t1\n", "2147483647"):
        assert path_id_in_range(raw), raw
        assert parsed_path_id(raw) is not None, raw
    for raw in (
        " 9223372036854775808 ",
        "+9223372036854775808",
        "2_147_483_648",
        "2147483648.0",
        "\t-2147483649\n",
    ):
        assert not path_id_in_range(raw), raw


def test_a_very_long_digit_string_never_raises(env):
    """A 4,301-digit decimal is past CPython's int/str conversion limit: a bare
    `int(raw)` raises `ValueError` inside the route wrapper, which was a 500. The route
    does not accept it as an integer either, so it is the same 422 any unparseable
    segment gets — and the guard must reach that answer without raising."""
    enormous = "9" * 4301
    assert parsed_path_id(enormous) is None
    assert path_id_in_range(enormous), "not an integer the route would accept: not ours to bound"


def test_a_4301_digit_path_id_is_422_not_500(env):
    client, _, settings = env
    enormous = "9" * 4301
    for path in (
        f"{PREFIX}/{enormous}",
        f"{PREFIX}/1/tasks/{enormous}",
        f"/api/v1/platform/people/{enormous}",
    ):
        response = client.get(path, headers=headers(settings, "admin"))
        assert response.status_code != 500, (path, response.text[:200])
        envelope(response, 422, code="VALIDATION_ERROR")


def test_a_whitespace_padded_out_of_range_path_id_is_the_generic_404(env):
    """`%20`-padded, so Starlette hands the guard a value with the whitespace still on
    it. Integer validation strips it and overflows; the guard has to see the same value.
    """
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    padded = "%209223372036854775808%20"
    cases = (
        ("GET", f"{PREFIX}/{padded}", None, {}),
        ("GET", f"{PREFIX}/{pid}/tasks/{padded}", None, {}),
        ("DELETE", f"{PREFIX}/{pid}/repo-link/{padded}", None, {"if_match": 1}),
        ("GET", f"/api/v1/platform/administration/users/{padded}", None, {}),
    )
    for method, path, body, extra in cases:
        response = client.request(method, path, json=body, headers=headers(settings, "admin", **extra))
        assert response.status_code != 500, (path, response.text[:200])
        envelope(response, 404)


def test_an_out_of_range_project_id_is_404_on_every_delivery_shape(env):
    client, db, settings = env
    pid = make_project(client, settings, "admin")["id"]
    task = make_task(client, settings, pid, key="t1")
    for big in OUT_OF_RANGE:
        cases = (
            ("GET", f"{PREFIX}/{big}", None, {}),
            ("GET", f"{PREFIX}/{big}/members", None, {}),
            ("GET", f"{PREFIX}/{big}/milestones", None, {}),
            ("GET", f"{PREFIX}/{big}/tasks", None, {}),
            ("GET", f"{PREFIX}/{big}/tasks/{task['id']}", None, {}),
            ("GET", f"{PREFIX}/{big}/progress", None, {}),
            ("GET", f"{PREFIX}/{big}/activity", None, {}),
            ("PATCH", f"{PREFIX}/{big}", {"name": "Renamed"}, {"if_match": 1}),
            ("POST", f"{PREFIX}/{big}/members", {"user_id": 1, "kind": "member"}, {"key": f"m{big}"}),
            ("POST", f"{PREFIX}/{big}/milestones", {"title": "M"}, {"key": f"ms{big}"}),
            ("POST", f"{PREFIX}/{big}/tasks", {"title": "T", "weight": 1}, {"key": f"t{big}"}),
            ("POST", f"{PREFIX}/{big}/scope/baseline", {}, {"key": f"b{big}", "if_match": 1}),
            ("POST", f"{PREFIX}/{big}/repo-link",
             {"provider": "github", "provider_repo_id": "R"}, {"key": f"r{big}"}),
            ("DELETE", f"{PREFIX}/{big}/repo-link/1", None, {"if_match": 1}),
        )
        for method, path, json_body, extra in cases:
            response = client.request(
                method, path, json=json_body, headers=headers(settings, "admin", **extra)
            )
            envelope(response, 404)
    # Nothing was created or touched on the way through.
    db.expire_all()
    assert db.scalar(select(DeliveryRepoLink.id)) is None


def test_an_out_of_range_child_id_is_404_on_reads_and_writes(env):
    client, _, settings = env
    pid = make_project(client, settings, "admin")["id"]
    for big in OUT_OF_RANGE:
        cases = (
            ("GET", f"{PREFIX}/{pid}/tasks/{big}", None, {}),
            ("PATCH", f"{PREFIX}/{pid}/tasks/{big}", {"description": "x"}, {"if_match": 1}),
            ("POST", f"{PREFIX}/{pid}/tasks/{big}/submit", {"note": ""}, {"if_match": 1}),
            ("POST", f"{PREFIX}/{pid}/tasks/{big}/accept", {"note": ""}, {"if_match": 1}),
            ("POST", f"{PREFIX}/{pid}/tasks/{big}/reopen", {"reason": "redo"}, {"if_match": 1}),
            ("POST", f"{PREFIX}/{pid}/tasks/{big}/commit", {}, {"if_match": 1}),
            ("POST", f"{PREFIX}/{pid}/tasks/{big}/uncommit", {"reason": "d"}, {"if_match": 1}),
            ("PATCH", f"{PREFIX}/{pid}/members/{big}", {"kind": "member"}, {"if_match": 1}),
            ("DELETE", f"{PREFIX}/{pid}/members/{big}", None, {"if_match": 1}),
            ("PATCH", f"{PREFIX}/{pid}/milestones/{big}", {"title": "M"}, {"if_match": 1}),
            ("DELETE", f"{PREFIX}/{pid}/milestones/{big}", None, {"if_match": 1}),
            ("DELETE", f"{PREFIX}/{pid}/repo-link/{big}", None, {"if_match": 1}),
        )
        for method, path, json_body, extra in cases:
            response = client.request(
                method, path, json=json_body, headers=headers(settings, "admin", **extra)
            )
            envelope(response, 404)


def test_an_out_of_range_id_is_404_on_the_other_platform_read_routes(env):
    """The W3 reads resolve their ids through `db.get` too, so they had the same 500."""
    client, _, settings = env
    for big in OUT_OF_RANGE:
        for path in (
            f"/api/v1/platform/performance/{big}",
            f"/api/v1/platform/people/{big}",
            f"/api/v1/platform/administration/users/{big}",
        ):
            envelope(client.get(path, headers=headers(settings, "admin")), 404)


def test_a_non_numeric_path_id_is_still_the_422_it_always_was(env):
    """The guard is about ids that cannot name a row, not about malformed requests."""
    client, _, settings = env
    response = client.get(f"{PREFIX}/not-a-number", headers=headers(settings, "admin"))
    envelope(response, 422, code="VALIDATION_ERROR")


# --------------------------------------------------------------------------- #
# 5. Cookie session + X-CSRF-Token on the delivery writes.
# --------------------------------------------------------------------------- #


def test_delivery_writes_work_under_a_cookie_session_with_csrf(env):
    """W4's suites all authenticated with bearer JWTs, so the cookie path that the SPA
    actually uses had no author-side coverage on these routes."""
    client, db, settings = env
    csrf = cookie_login(client, "admin")
    auth = {CSRF_HEADER: csrf}

    created = client.post(
        PREFIX, json={"slug": "cookied", "name": "Cookied"},
        headers={**auth, "Idempotency-Key": "ck-1"},
    )
    project = data_of(created, 201)
    pid = project["id"]

    renamed = client.patch(
        f"{PREFIX}/{pid}", json={"name": "Renamed"},
        headers={**auth, "If-Match": f'"{project["version"]}"'},
    )
    assert data_of(renamed, 200)["name"] == "Renamed"

    member = client.post(
        f"{PREFIX}/{pid}/members", json={"user_id": user_id(db, "viewer"), "kind": "member"},
        headers={**auth, "Idempotency-Key": "ck-2"},
    )
    data_of(member, 201)

    link = client.post(
        f"{PREFIX}/{pid}/repo-link", json={"provider": "github", "provider_repo_id": "R_ck"},
        headers={**auth, "Idempotency-Key": "ck-3"},
    )
    link_id = data_of(link, 201)["id"]

    removed = client.delete(
        f"{PREFIX}/{pid}/repo-link/{link_id}", headers={**auth, "If-Match": '"1"'}
    )
    assert data_of(removed, 200) == {"deleted": True}


def test_a_cookie_session_delivery_write_without_csrf_is_refused(env):
    """Every unsafe method, no `X-CSRF-Token`: 403, and nothing is written. A *wrong*
    token is refused the same way, so a stolen cookie alone buys nothing."""
    client, db, settings = env
    csrf = cookie_login(client, "admin")
    project = data_of(
        client.post(
            PREFIX, json={"slug": "guarded", "name": "Guarded"},
            headers={CSRF_HEADER: csrf, "Idempotency-Key": "cg-1"},
        ),
        201,
    )
    pid = project["id"]
    link_id = data_of(
        client.post(
            f"{PREFIX}/{pid}/repo-link", json={"provider": "github", "provider_repo_id": "R_g"},
            headers={CSRF_HEADER: csrf, "Idempotency-Key": "cg-2"},
        ),
        201,
    )["id"]

    writes = (
        ("POST", PREFIX, {"slug": "sneak", "name": "Sneak"}, {"Idempotency-Key": "cg-3"}),
        ("PATCH", f"{PREFIX}/{pid}", {"name": "Sneak"}, {"If-Match": '"1"'}),
        ("POST", f"{PREFIX}/{pid}/members",
         {"user_id": user_id(db, "viewer"), "kind": "member"}, {"Idempotency-Key": "cg-4"}),
        ("POST", f"{PREFIX}/{pid}/milestones", {"title": "M"}, {"Idempotency-Key": "cg-5"}),
        ("POST", f"{PREFIX}/{pid}/tasks", {"title": "T", "weight": 1}, {"Idempotency-Key": "cg-6"}),
        ("POST", f"{PREFIX}/{pid}/scope/baseline", {},
         {"Idempotency-Key": "cg-7", "If-Match": '"1"'}),
        ("POST", f"{PREFIX}/{pid}/repo-link", {"provider": "github", "provider_repo_id": "R_x"},
         {"Idempotency-Key": "cg-8"}),
        ("DELETE", f"{PREFIX}/{pid}/repo-link/{link_id}", None, {"If-Match": '"1"'}),
    )
    for method, path, json_body, extra in writes:
        for sent in ({}, {CSRF_HEADER: "synthetic-not-the-session-token"}):
            response = client.request(method, path, json=json_body, headers={**sent, **extra})
            assert response.status_code == 403, (method, path, sent, response.text)
            assert response.json()["error"]["code"] == "HTTP_ERROR"

    db.expire_all()
    # Refused means refused: the link is still there and no second project appeared.
    assert db.get(DeliveryRepoLink, link_id) is not None
    assert data_of(client.get(PREFIX, headers=headers(settings, "admin")), 200)["total"] == 1


def test_a_cookie_session_read_needs_no_csrf(env):
    """Only the unsafe methods are gated; a GET under the same cookie still works, so
    the 403s above are about CSRF and not about the session."""
    client, _, settings = env
    cookie_login(client, "admin")
    data_of(client.get(PREFIX), 200)
