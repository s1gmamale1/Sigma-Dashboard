"""W5 read models (plan §3, §4, §5): the added fields, the Reviews queue and the cost.

Covers plan test rows 9.1 (field provenance), 9.4 (Reviews-queue authority, minus the
`task.accept` assertion that lands with `allowed_actions`), 9.6 (generic 404 preserved),
9.7 (query counts), 9.8 (pagination totality), 9.9 (`complete` is never a rounding
artefact), 9.10 (member references are actionable), 9.11 (task history excludes
baselines) and 9.12 (Home names disclose nothing new).

Runs on SQLite and PostgreSQL 17 through the existing `db_engine` fixture. Synthetic
data only.
"""

from datetime import date, timedelta

import pytest
from sqlalchemy import event, select

from backend.app.models import (
    AttendanceRecord,
    DeliveryProject,
    DeliveryProjectMember,
    Person,
    User,
)
from backend.app.platform.delivery.concurrency import project_authority
from backend.tests._w4_helpers import (
    PREFIX,
    add_member,
    advance_to_in_review,
    data_of,
    env,  # noqa: F401 — fixture
    envelope,
    headers,
    make_project,
    make_task,
    patch_task,
    progress_of,
    task_action,
    user_id,
)

REVIEWS = "/api/v1/platform/reviews"


# --------------------------------------------------------------------------- #
# Helpers.
# --------------------------------------------------------------------------- #


def make_milestone(client, settings, project_id, *, title="M1", sort_order=0, actor="admin"):
    response = client.post(
        f"{PREFIX}/{project_id}/milestones",
        json={"title": title, "sort_order": sort_order},
        headers=headers(settings, actor, key=f"ms-{project_id}-{title}"),
    )
    return data_of(response, 201)


def commit_task(client, settings, project_id, task, *, actor="admin"):
    return task_action(client, settings, project_id, task, "commit", actor=actor)


def stale_manager_row(db, project_id, user_id_value):
    """A `kind='manager'` row held by a `viewer`, written straight to the table.

    The API refuses it (`422 MEMBER_ROLE_NOT_ELIGIBLE`), which is exactly why this exists:
    authority re-reads the live `users.role`, so such a row must grant nothing — and the
    only way to get one is the data-hygiene path the constraint is a backstop for.
    """
    db.add(DeliveryProjectMember(project_id=project_id, user_id=user_id_value, kind="manager"))
    db.commit()


def get_project(client, settings, project_id, *, actor="admin", status_code=200):
    return envelope(
        client.get(f"{PREFIX}/{project_id}", headers=headers(settings, actor)), status_code
    )["data"]


def assert_empty_queue(payload):
    """An empty queue still carries its typed summary and submitter list."""
    assert payload["items"] == [] and payload["total"] == 0
    assert payload["submitters"] == [] and payload["submitters_total"] == 0
    assert payload["summary"]["total_weight"] == 0
    assert payload["summary"]["median_wait_seconds"] is None
    assert payload["summary"]["oldest_submitted_at"] is None
    assert [bucket["count"] for bucket in payload["summary"]["age_buckets"]] == [0, 0, 0, 0]


def portfolio(client, settings, *, actor="admin", query=""):
    return data_of(client.get(f"{PREFIX}{query}", headers=headers(settings, actor)), 200)


def tasks_of(client, settings, project_id, *, actor="admin", query=""):
    return data_of(
        client.get(f"{PREFIX}/{project_id}/tasks{query}", headers=headers(settings, actor)), 200
    )


class QueryCounter:
    """Counts **every** statement a request issues — the auth dependency's reads,
    `visible_project_ids`, authority loads and all. The assertion is the *equality*
    across page sizes, never an absolute figure: an absolute number is a brittle
    restatement of the implementation, while equality is the property that fails the
    moment anything becomes per-item."""

    def __init__(self, engine):
        self.engine = engine
        self.count = 0

    def _hook(self, *_args, **_kwargs):
        self.count += 1

    def __enter__(self):
        self.count = 0
        event.listen(self.engine, "before_cursor_execute", self._hook)
        return self

    def __exit__(self, *_exc):
        event.remove(self.engine, "before_cursor_execute", self._hook)
        return False


# --------------------------------------------------------------------------- #
# 9.1 — field provenance. Every fixture makes the named column differ from every
# other candidate, so a value copied from the wrong source cannot pass.
# --------------------------------------------------------------------------- #


def test_portfolio_and_detail_name_their_sources(env):
    client, db, settings = env
    manager_id = user_id(db, "manager")
    viewer_id = user_id(db, "viewer")
    project = make_project(client, settings, slug="provenance")
    manager_member = add_member(client, settings, project["id"], manager_id, kind="manager")
    # A `viewer` holding a stale `kind='manager'` row: authority re-reads the live
    # account tier, so this person is **not** a manager and must not be listed as one.
    stale_manager_row(db, project["id"], viewer_id)

    item = next(row for row in portfolio(client, settings)["items"] if row["id"] == project["id"])
    assert item["created_by"] == {
        "user_id": user_id(db, "admin"),
        "username": "admin",
        "display_name": "Admin",
    }
    assert item["created_by"]["user_id"] == project["created_by_user_id"]
    listed_managers = {row["user_id"]: row for row in item["managers"]}
    assert viewer_id not in listed_managers
    assert listed_managers[manager_id] == {
        "user_id": manager_id,
        "username": "manager",
        "display_name": "Manager",
        "member_id": manager_member["id"],
        "member_version": manager_member["version"],
    }
    assert item["my_authority"] == "admin"

    detail = get_project(client, settings, project["id"])
    assert detail["created_by"] == item["created_by"]
    assert detail["managers"] == item["managers"]
    # `create_project` makes its creator a manager, so the admin is listed too — proving
    # the list is the manager *rows*, filtered by live account tier, not a guess.
    assert set(listed_managers) == {manager_id, user_id(db, "admin")}


def test_task_references_resolve_from_their_own_columns(env):
    client, db, settings = env
    project = make_project(client, settings, slug="refs")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    add_member(client, settings, project["id"], user_id(db, "manager"), kind="manager")
    milestone = make_milestone(client, settings, project["id"], title="Phase one")
    task = make_task(
        client, settings, project["id"], assignee=viewer_id, milestone_id=milestone["id"]
    )
    submitted = advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    accepted = task_action(client, settings, project["id"], submitted, "accept", actor="manager")

    detail = data_of(
        client.get(
            f"{PREFIX}/{project['id']}/tasks/{accepted['id']}", headers=headers(settings, "admin")
        ),
        200,
    )
    # Four distinct people and one milestone: assignee ≠ submitter ≠ accepter ≠ creator.
    assert detail["assignee"]["username"] == "viewer"
    assert detail["assignee"]["user_id"] == detail["assignee_user_id"]
    assert detail["submitted_by"]["username"] == "viewer"
    assert detail["accepted_by"]["username"] == "manager"
    assert detail["accepted_by"]["user_id"] == detail["accepted_by_user_id"]
    assert detail["milestone"] == {"id": milestone["id"], "title": "Phase one"}
    # No credential material ever rides along with a name.
    for ref in (detail["assignee"], detail["submitted_by"], detail["accepted_by"]):
        assert set(ref) == {"user_id", "username", "display_name"}

    listed = next(
        row for row in tasks_of(client, settings, project["id"])["items"] if row["id"] == task["id"]
    )
    assert listed["assignee"] == detail["assignee"]
    assert listed["milestone"] == detail["milestone"]


def test_activity_names_its_actor_and_progress_names_its_baseline_author(env):
    client, db, settings = env
    project = make_project(client, settings, slug="actors")
    add_member(client, settings, project["id"], user_id(db, "manager"), kind="manager")
    task = make_task(client, settings, project["id"], weight=4)
    # The committer is `manager`; the baseline author is `admin`. Two different people,
    # so a value read from the wrong column cannot pass.
    commit_task(client, settings, project["id"], task, actor="manager")
    client.post(
        f"{PREFIX}/{project['id']}/scope/baseline",
        json={"reason": "agreed"},
        headers=headers(settings, "admin", key="baseline-1", if_match=get_project(
            client, settings, project["id"]
        )["version"]),
    )

    activity = data_of(
        client.get(f"{PREFIX}/{project['id']}/activity", headers=headers(settings, "admin")), 200
    )
    committed = next(row for row in activity["items"] if row["kind"] == "task_committed")
    assert committed["actor"] == {
        "user_id": user_id(db, "manager"),
        "username": "manager",
        "display_name": "Manager",
    }
    assert committed["actor"]["user_id"] == committed["actor_user_id"]

    progress = progress_of(client, settings, project["id"])
    assert progress["baseline"]["created_by"]["username"] == "admin"
    assert progress["original_baseline"]["created_by"]["username"] == "admin"


def test_milestone_rollup_matches_progress(env):
    client, db, settings = env
    project = make_project(client, settings, slug="rollup")
    first = make_milestone(client, settings, project["id"], title="One", sort_order=0)
    second = make_milestone(client, settings, project["id"], title="Two", sort_order=1)
    done = make_task(client, settings, project["id"], weight=3, title="Done", milestone_id=first["id"])
    open_task = make_task(
        client, settings, project["id"], weight=7, title="Open", milestone_id=first["id"]
    )
    committed = commit_task(client, settings, project["id"], done)
    commit_task(client, settings, project["id"], open_task)
    moved = patch_task(client, settings, project["id"], committed, {"status": "in_progress"})
    submitted = task_action(client, settings, project["id"], moved, "submit")
    task_action(client, settings, project["id"], submitted, "accept", actor="admin2")

    listed = data_of(
        client.get(f"{PREFIX}/{project['id']}/milestones", headers=headers(settings, "admin")), 200
    )
    by_id = {row["id"]: row["rollup"] for row in listed["items"]}
    assert by_id[first["id"]] == {
        "committed_weight": 10,
        "accepted_weight": 3,
        "committed_task_count": 2,
        "accepted_task_count": 1,
        "complete": False,
    }
    # A milestone with no committed task reports zeros and is **not** complete.
    assert by_id[second["id"]] == {
        "committed_weight": 0,
        "accepted_weight": 0,
        "committed_task_count": 0,
        "accepted_task_count": 0,
        "complete": False,
    }
    from_progress = {
        row["milestone_id"]: row for row in progress_of(client, settings, project["id"])["milestones"]
    }
    assert from_progress[first["id"]]["committed_weight"] == by_id[first["id"]]["committed_weight"]
    assert from_progress[first["id"]]["accepted_weight"] == by_id[first["id"]]["accepted_weight"]


# --------------------------------------------------------------------------- #
# 9.9 — `complete` is never a rounding artefact.
# --------------------------------------------------------------------------- #


def test_complete_is_never_a_rounding_artefact(env):
    """60000/60001 rounds to 100.00 % and is **not** complete — asserted through the
    portfolio's per-project progress as well as `/progress`."""
    client, _db, settings = env
    project = make_project(client, settings, slug="rounding")
    # 1000 is the per-task ceiling, so the 60001 denominator is built from 61 tasks.
    accepted_weight = 0
    for index in range(60):
        task = make_task(client, settings, project["id"], weight=1000, title=f"T{index}")
        committed = commit_task(client, settings, project["id"], task)
        moved = patch_task(client, settings, project["id"], committed, {"status": "in_progress"})
        submitted = task_action(client, settings, project["id"], moved, "submit")
        task_action(client, settings, project["id"], submitted, "accept", actor="admin2")
        accepted_weight += 1000
    remainder = make_task(client, settings, project["id"], weight=1, title="Remainder")
    commit_task(client, settings, project["id"], remainder)

    progress = progress_of(client, settings, project["id"])
    assert progress["ratio"] == {"numerator": accepted_weight, "denominator": accepted_weight + 1}
    assert progress["complete"] is False
    item = next(row for row in portfolio(client, settings)["items"] if row["id"] == project["id"])
    assert item["progress"] == {
        "ratio": {"numerator": accepted_weight, "denominator": accepted_weight + 1},
        "complete": False,
    }
    assert item["counts"]["committed_tasks"] == 61


def test_empty_scope_is_not_complete_in_the_portfolio(env):
    client, _db, settings = env
    project = make_project(client, settings, slug="empty-scope")
    item = next(row for row in portfolio(client, settings)["items"] if row["id"] == project["id"])
    assert item["progress"] == {"ratio": {"numerator": 0, "denominator": 0}, "complete": False}
    # `create_project` makes its creator the project's first manager, so `members` is 1.
    assert item["counts"] == {"milestones": 0, "tasks": 0, "committed_tasks": 0, "members": 1}


# --------------------------------------------------------------------------- #
# 9.10 — member references are actionable without an intervening GET /members.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("source", ("portfolio", "detail"))
def test_member_references_are_actionable(env, source):
    client, db, settings = env
    project = make_project(client, settings, slug=f"actionable-{source}")
    manager_id = user_id(db, "manager")
    add_member(client, settings, project["id"], manager_id, kind="manager")
    add_member(client, settings, project["id"], user_id(db, "manager2"), kind="manager")

    if source == "portfolio":
        read = next(row for row in portfolio(client, settings)["items"] if row["id"] == project["id"])
    else:
        read = get_project(client, settings, project["id"])
    reference = next(row for row in read["managers"] if row["user_id"] == manager_id)

    # Straight from the read, with no `GET /members` in between: `PATCH` then `DELETE`,
    # both taking `If-Match` against the **membership's** version.
    patched = data_of(
        client.patch(
            f"{PREFIX}/{project['id']}/members/{reference['member_id']}",
            json={"kind": "member"},
            headers=headers(
                settings, "admin", key=f"patch-{source}", if_match=reference["member_version"]
            ),
        ),
        200,
    )
    assert patched["kind"] == "member"
    deleted = data_of(
        client.delete(
            f"{PREFIX}/{project['id']}/members/{reference['member_id']}",
            headers=headers(
                settings, "admin", key=f"delete-{source}", if_match=patched["version"]
            ),
        ),
        200,
    )
    assert deleted == {"deleted": True}


# --------------------------------------------------------------------------- #
# 9.11 — task history excludes baselines by design.
# --------------------------------------------------------------------------- #


def test_task_history_excludes_baselines_which_live_on_activity(env):
    client, _db, settings = env
    project = make_project(client, settings, slug="history")
    task = make_task(client, settings, project["id"], weight=5)
    commit_task(client, settings, project["id"], task)
    version = get_project(client, settings, project["id"])["version"]
    data_of(
        client.post(
            f"{PREFIX}/{project['id']}/scope/baseline",
            json={"reason": "agreed"},
            headers=headers(settings, "admin", key="baseline-h", if_match=version),
        ),
        201,
    )

    detail = data_of(
        client.get(
            f"{PREFIX}/{project['id']}/tasks/{task['id']}", headers=headers(settings, "admin")
        ),
        200,
    )
    kinds = [row["kind"] for row in detail["history"]]
    assert "task_committed" in kinds
    # `baseline_set` rows carry `task_id = NULL`, so a `task_id = :id` filter excludes
    # every one of them by construction.
    assert "baseline_set" not in kinds
    assert detail["history_total"] == len(detail["history"])
    assert all(row["task_id"] == task["id"] for row in detail["history"])

    from_activity = data_of(
        client.get(
            f"{PREFIX}/{project['id']}/activity?kind=baseline_set",
            headers=headers(settings, "admin"),
        ),
        200,
    )
    assert from_activity["total"] == 1
    assert from_activity["items"][0]["task_id"] is None


def test_task_history_pages_newest_first(env):
    client, _db, settings = env
    project = make_project(client, settings, slug="history-page")
    task = make_task(client, settings, project["id"], weight=5)
    for index in range(3):
        current = data_of(
            client.get(
                f"{PREFIX}/{project['id']}/tasks/{task['id']}", headers=headers(settings, "admin")
            ),
            200,
        )
        patch_task(client, settings, project["id"], current, {"weight": 6 + index})

    full = data_of(
        client.get(
            f"{PREFIX}/{project['id']}/tasks/{task['id']}?limit=100",
            headers=headers(settings, "admin"),
        ),
        200,
    )
    assert full["history_total"] == 3
    first_page = data_of(
        client.get(
            f"{PREFIX}/{project['id']}/tasks/{task['id']}?limit=1",
            headers=headers(settings, "admin"),
        ),
        200,
    )
    assert first_page["history_total"] == 3
    assert len(first_page["history"]) == 1
    assert first_page["history"][0]["id"] == full["history"][0]["id"]
    assert [row["id"] for row in full["history"]] == sorted(
        (row["id"] for row in full["history"]), reverse=True
    )


# --------------------------------------------------------------------------- #
# 9.8 — pagination totality on a frozen dataset, for every `order` value.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("order", ("id", "board", "review_age"))
def test_every_order_is_total_on_a_frozen_dataset(env, order):
    """Rows that tie on every sort key except `id`, paged at size 1 with no concurrent
    writes, must yield every row exactly once. The claim is the *total ordering*; offset
    pagination promises nothing across a change and this test does not pretend it does.
    """
    client, db, settings = env
    project = make_project(client, settings, slug=f"order-{order.replace('_', '-')}")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    # Two milestones with the **same** sort_order, plus tasks with no milestone at all:
    # the board order must still be total, and the null group must land last on both
    # engines despite PostgreSQL and SQLite disagreeing on default null ordering.
    first = make_milestone(client, settings, project["id"], title="A", sort_order=5)
    second = make_milestone(client, settings, project["id"], title="B", sort_order=5)
    created = []
    for index in range(6):
        milestone_id = (first["id"], second["id"], None)[index % 3]
        created.append(
            make_task(
                client,
                settings,
                project["id"],
                title=f"T{index}",
                assignee=viewer_id,
                milestone_id=milestone_id,
            )
        )
    # Half the tasks reach `in_review`, so `submitted_at` is null for the rest: the
    # `review_age` order has to put that null group last and stay total inside it.
    for task in created[:3]:
        advance_to_in_review(client, settings, project["id"], task, submitter="viewer")

    whole = tasks_of(client, settings, project["id"], query=f"?order={order}&limit=100")
    assert whole["total"] == len(created)
    paged = []
    for offset in range(whole["total"]):
        page = tasks_of(
            client, settings, project["id"], query=f"?order={order}&limit=1&offset={offset}"
        )
        assert len(page["items"]) == 1
        paged.append(page["items"][0]["id"])
    assert paged == [row["id"] for row in whole["items"]]
    assert sorted(paged) == sorted(row["id"] for row in created)


def test_board_order_groups_by_milestone_and_review_age_by_submission(env):
    client, db, settings = env
    project = make_project(client, settings, slug="order-shape")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    late = make_milestone(client, settings, project["id"], title="Late", sort_order=9)
    early = make_milestone(client, settings, project["id"], title="Early", sort_order=1)
    in_late = make_task(
        client, settings, project["id"], title="L", milestone_id=late["id"], assignee=viewer_id
    )
    unassigned = make_task(client, settings, project["id"], title="U")
    in_early = make_task(client, settings, project["id"], title="E", milestone_id=early["id"])

    board = tasks_of(client, settings, project["id"], query="?order=board&limit=100")
    assert [row["id"] for row in board["items"]] == [in_early["id"], in_late["id"], unassigned["id"]]
    # Default is unchanged: `id` only, so no W4 caller's behaviour moves.
    default = tasks_of(client, settings, project["id"], query="?limit=100")
    assert [row["id"] for row in default["items"]] == sorted(
        row["id"] for row in (in_late, unassigned, in_early)
    )

    advance_to_in_review(client, settings, project["id"], in_late, submitter="viewer")
    by_age = tasks_of(client, settings, project["id"], query="?order=review_age&limit=100")
    assert by_age["items"][0]["id"] == in_late["id"]
    assert [row["id"] for row in by_age["items"][1:]] == sorted(
        row["id"] for row in (unassigned, in_early)
    )


def test_an_unknown_order_value_is_a_422(env):
    client, _db, settings = env
    project = make_project(client, settings, slug="order-bad")
    response = client.get(
        f"{PREFIX}/{project['id']}/tasks?order=whatever", headers=headers(settings, "admin")
    )
    envelope(response, 422, code="VALIDATION_ERROR")


# --------------------------------------------------------------------------- #
# 9.7 — query counts: identical at page size 1 and page size 100.
# --------------------------------------------------------------------------- #


def _seed_portfolio(client, settings, db, count, *, member="manager"):
    member_id = user_id(db, member)
    for index in range(count):
        project = make_project(client, settings, slug=f"bulk-{index}")
        add_member(client, settings, project["id"], member_id, kind="manager")
        task = make_task(client, settings, project["id"], weight=2, title=f"T{index}")
        commit_task(client, settings, project["id"], task)
        make_milestone(client, settings, project["id"], title=f"M{index}")


@pytest.mark.parametrize("actor", ("admin", "manager"))
def test_the_portfolio_cost_does_not_depend_on_page_size(env, actor, db_engine):
    client, db, settings = env
    _seed_portfolio(client, settings, db, 12)
    with QueryCounter(db_engine) as counter:
        small = portfolio(client, settings, actor=actor, query="?limit=1")
        one = counter.count
        counter.count = 0
        large = portfolio(client, settings, actor=actor, query="?limit=100")
        hundred = counter.count
    assert len(small["items"]) == 1 and len(large["items"]) == 12
    assert one == hundred, f"portfolio went per-item: {one} vs {hundred}"


@pytest.mark.parametrize("order", ("id", "board", "review_age"))
def test_the_task_list_cost_does_not_depend_on_page_size(env, order, db_engine):
    client, db, settings = env
    project = make_project(client, settings, slug="cost-tasks")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    milestone = make_milestone(client, settings, project["id"], title="M")
    for index in range(12):
        make_task(
            client,
            settings,
            project["id"],
            title=f"T{index}",
            assignee=viewer_id if index % 2 else None,
            milestone_id=milestone["id"] if index % 3 else None,
        )
    with QueryCounter(db_engine) as counter:
        tasks_of(client, settings, project["id"], query=f"?order={order}&limit=1")
        one = counter.count
        counter.count = 0
        tasks_of(client, settings, project["id"], query=f"?order={order}&limit=100")
        hundred = counter.count
    assert one == hundred, f"task list went per-item: {one} vs {hundred}"


def test_the_activity_feed_cost_does_not_depend_on_page_size(env, db_engine):
    client, _db, settings = env
    project = make_project(client, settings, slug="cost-activity")
    for index in range(8):
        task = make_task(client, settings, project["id"], weight=1, title=f"T{index}")
        commit_task(client, settings, project["id"], task)
    with QueryCounter(db_engine) as counter:
        client.get(
            f"{PREFIX}/{project['id']}/activity?limit=1", headers=headers(settings, "admin")
        )
        one = counter.count
        counter.count = 0
        client.get(
            f"{PREFIX}/{project['id']}/activity?limit=100", headers=headers(settings, "admin")
        )
        hundred = counter.count
    assert one == hundred, f"activity feed went per-item: {one} vs {hundred}"


def test_the_reviews_queue_cost_does_not_depend_on_page_size(env, db_engine):
    client, db, settings = env
    viewer_id = user_id(db, "viewer")
    for index in range(6):
        project = make_project(client, settings, slug=f"queue-cost-{index}")
        add_member(client, settings, project["id"], viewer_id)
        milestone = make_milestone(client, settings, project["id"], title=f"M{index}")
        task = make_task(
            client,
            settings,
            project["id"],
            title=f"T{index}",
            assignee=viewer_id,
            milestone_id=milestone["id"],
        )
        advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    with QueryCounter(db_engine) as counter:
        data_of(client.get(f"{REVIEWS}?limit=1", headers=headers(settings, "admin")), 200)
        one = counter.count
        counter.count = 0
        large = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "admin")), 200)
        hundred = counter.count
    assert len(large["items"]) == 6
    assert one == hundred, f"reviews queue went per-item: {one} vs {hundred}"


# --------------------------------------------------------------------------- #
# 9.4 — the Reviews queue's authority, as SQL. (`task.accept` eligibility lands with
# `allowed_actions`.)
# --------------------------------------------------------------------------- #


def test_the_queue_sql_equals_project_authority(env):
    """The one place an authorization rule must exist twice — a cross-project filter
    cannot be a Python function — so the duplication is paid for here: over a matrix of
    roles x membership kinds, the project ids the SQL returns must equal the ids for
    which `project_authority` resolves to `admin` or `manager`."""
    client, db, settings = env
    viewer_id = user_id(db, "viewer")
    layouts = (
        ("none", None),
        ("member", "member"),
        ("manager", "manager"),
    )
    # `viewer` is the assignee and submitter on every project, so it always holds a
    # plain member row; the matrix actors are the ones whose authority varies.
    for actor in ("manager", "manager2", "viewer2", "admin2"):
        for name, kind in layouts:
            project = make_project(client, settings, slug=f"q-{actor}-{name}")
            add_member(client, settings, project["id"], viewer_id)
            if kind == "manager" and actor == "viewer2":
                # The API refuses a viewer a manager-kind row, so this is the stale-row
                # case: it must grant no acceptance authority and no queue visibility.
                stale_manager_row(db, project["id"], user_id(db, actor))
            elif kind is not None:
                add_member(client, settings, project["id"], user_id(db, actor), kind=kind)
            task = make_task(client, settings, project["id"], assignee=viewer_id, title="T")
            advance_to_in_review(client, settings, project["id"], task, submitter="viewer")

    every_project = db.scalars(select(DeliveryProject)).all()
    for actor in ("admin", "admin2", "manager", "manager2", "viewer", "viewer2"):
        account = db.scalar(select(User).where(User.username == actor))
        expected = {
            project.id
            for project in every_project
            if project_authority(db, account, project) in ("admin", "manager")
        }
        queue = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, actor)), 200)
        assert {row["project"]["id"] for row in queue["items"]} == expected, actor
        assert queue["total"] == len(expected)


def test_a_viewer_and_an_unassigned_manager_get_an_empty_queue(env):
    client, db, settings = env
    project = make_project(client, settings, slug="queue-empty")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    # `manager2` holds a *member* row, not a manager one: an account tier is not
    # acceptance authority.
    add_member(client, settings, project["id"], user_id(db, "manager2"), kind="member")
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    advance_to_in_review(client, settings, project["id"], task, submitter="viewer")

    for actor in ("viewer", "viewer2", "manager", "manager2"):
        assert_empty_queue(data_of(client.get(REVIEWS, headers=headers(settings, actor)), 200))
    assert data_of(client.get(REVIEWS, headers=headers(settings, "admin")), 200)["total"] == 1


def test_a_stale_manager_row_held_by_a_viewer_grants_no_queue_access(env):
    client, db, settings = env
    project = make_project(client, settings, slug="queue-stale")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    stale_manager_row(db, project["id"], user_id(db, "viewer2"))
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    assert data_of(client.get(REVIEWS, headers=headers(settings, "viewer2")), 200)["total"] == 0
    assert data_of(client.get(REVIEWS, headers=headers(settings, "admin")), 200)["total"] == 1


def test_the_project_filter_never_confirms_a_project_exists(env):
    client, db, settings = env
    mine = make_project(client, settings, slug="queue-mine")
    theirs = make_project(client, settings, slug="queue-theirs")
    manager_id = user_id(db, "manager")
    viewer_id = user_id(db, "viewer")
    for project in (mine, theirs):
        add_member(client, settings, project["id"], viewer_id)
        task = make_task(client, settings, project["id"], assignee=viewer_id)
        advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    add_member(client, settings, mine["id"], manager_id, kind="manager")

    narrowed = data_of(
        client.get(f"{REVIEWS}?project_id={mine['id']}", headers=headers(settings, "manager")), 200
    )
    assert [row["project"]["id"] for row in narrowed["items"]] == [mine["id"]]
    # A project the caller has no manager authority on is an empty list, **never** a 404
    # that would confirm it exists — and the same empty list a missing id returns.
    for project_id in (theirs["id"], 9_999_999):
        assert_empty_queue(
            data_of(
                client.get(
                    f"{REVIEWS}?project_id={project_id}", headers=headers(settings, "manager")
                ),
                200,
            )
        )


def test_the_queue_carries_the_task_shape_and_waiting_since(env):
    client, db, settings = env
    project = make_project(client, settings, slug="queue-shape")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    milestone = make_milestone(client, settings, project["id"], title="Phase")
    task = make_task(
        client, settings, project["id"], assignee=viewer_id, milestone_id=milestone["id"]
    )
    submitted = advance_to_in_review(client, settings, project["id"], task, submitter="viewer")

    row = data_of(client.get(REVIEWS, headers=headers(settings, "admin")), 200)["items"][0]
    assert row["project"] == {"id": project["id"], "slug": project["slug"], "name": project["name"]}
    assert row["task"]["assignee"]["username"] == "viewer"
    assert row["task"]["submitted_by"]["username"] == "viewer"
    assert row["task"]["milestone"] == {"id": milestone["id"], "title": "Phase"}
    # Same column, named for the screen — no new source.
    assert row["waiting_since"] == row["task"]["submitted_at"] == submitted["submitted_at"]


def test_the_queue_orders_oldest_waiting_first_and_filters_by_assignee(env):
    client, db, settings = env
    project = make_project(client, settings, slug="queue-order")
    viewer_id = user_id(db, "viewer")
    other_id = user_id(db, "viewer2")
    add_member(client, settings, project["id"], viewer_id)
    add_member(client, settings, project["id"], other_id)
    first = make_task(client, settings, project["id"], title="First", assignee=viewer_id)
    second = make_task(client, settings, project["id"], title="Second", assignee=other_id)
    advance_to_in_review(client, settings, project["id"], first, submitter="viewer")
    advance_to_in_review(client, settings, project["id"], second, submitter="viewer2")

    queue = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "admin")), 200)
    assert [row["task"]["id"] for row in queue["items"]] == [first["id"], second["id"]]
    filtered = data_of(
        client.get(f"{REVIEWS}?assignee_user_id={other_id}", headers=headers(settings, "admin")), 200
    )
    assert [row["task"]["id"] for row in filtered["items"]] == [second["id"]]
    assert filtered["total"] == 1


def test_only_in_review_tasks_enter_the_queue(env):
    client, db, settings = env
    project = make_project(client, settings, slug="queue-status")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    submitted = advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    assert data_of(client.get(REVIEWS, headers=headers(settings, "admin")), 200)["total"] == 1
    task_action(client, settings, project["id"], submitted, "accept", actor="admin2")
    assert_empty_queue(data_of(client.get(REVIEWS, headers=headers(settings, "admin")), 200))


def test_the_queue_refuses_an_anonymous_caller(env):
    """No credential is a 401 before any authority is resolved; the queue's own area gate
    (`require_area("projects")`) would then be the generic 404, never a 403."""
    client, _db, settings = env
    envelope(client.get(REVIEWS), 401)


# --------------------------------------------------------------------------- #
# 9.6 — the generic 404 survives every added field.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("actor", ("viewer2", "manager2"))
def test_outsiders_get_the_generic_404_with_no_added_field_leaking(env, actor):
    client, db, settings = env
    project = make_project(client, settings, slug="secret")
    add_member(client, settings, project["id"], user_id(db, "viewer"))
    task = make_task(client, settings, project["id"], title="Secret task")
    milestone = make_milestone(client, settings, project["id"], title="Secret milestone")
    paths = (
        f"{PREFIX}/{project['id']}",
        f"{PREFIX}/{project['id']}/members",
        f"{PREFIX}/{project['id']}/milestones",
        f"{PREFIX}/{project['id']}/tasks",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}",
        f"{PREFIX}/{project['id']}/activity",
        f"{PREFIX}/{project['id']}/progress",
    )
    for path in paths:
        response = client.get(path, headers=headers(settings, actor))
        body = envelope(response, 404)
        assert body["error"]["message"] == "Not found"
        assert "ETag" not in response.headers
        # No name, title or version may ride on the refusal path.
        for leak in ("Secret task", "Secret milestone", "secret", "admin", "Admin"):
            assert leak not in response.text, path


def test_a_cross_project_child_id_is_the_same_generic_404(env):
    client, _db, settings = env
    mine = make_project(client, settings, slug="mine")
    theirs = make_project(client, settings, slug="theirs")
    foreign = make_task(client, settings, theirs["id"], title="Foreign")
    response = client.get(
        f"{PREFIX}/{mine['id']}/tasks/{foreign['id']}", headers=headers(settings, "admin")
    )
    body = envelope(response, 404)
    assert body["error"]["message"] == "Not found"
    assert "Foreign" not in response.text
    assert "ETag" not in response.headers


def test_the_portfolio_hides_projects_an_actor_cannot_see(env):
    client, db, settings = env
    hidden = make_project(client, settings, slug="hidden")
    visible = make_project(client, settings, slug="visible")
    add_member(client, settings, visible["id"], user_id(db, "manager"), kind="manager")
    listed = portfolio(client, settings, actor="manager")
    assert [row["id"] for row in listed["items"]] == [visible["id"]]
    assert listed["total"] == 1
    assert str(hidden["slug"]) not in str(listed)
    assert listed["items"][0]["my_authority"] == "manager"
    # A manager with no membership at all gets the same empty list a non-member gets.
    empty = portfolio(client, settings, actor="manager2")
    assert empty["items"] == [] and empty["total"] == 0
    # The early return still builds the collection capability: this caller is exactly the
    # one who needs to be told they may create a project.
    assert empty["allowed_actions"] == {
        "project.create": {"authorized": True, "eligible": None, "reason": None}
    }


def test_my_authority_is_batched_but_identical_to_the_write_paths_rule(env):
    client, db, settings = env
    as_member = make_project(client, settings, slug="as-member")
    as_manager = make_project(client, settings, slug="as-manager")
    manager_id = user_id(db, "manager")
    add_member(client, settings, as_member["id"], manager_id, kind="member")
    add_member(client, settings, as_manager["id"], manager_id, kind="manager")
    listed = portfolio(client, settings, actor="manager", query="?limit=100")
    by_id = {row["id"]: row["my_authority"] for row in listed["items"]}
    assert by_id == {as_member["id"]: "member", as_manager["id"]: "manager"}
    for project_id, expected in by_id.items():
        assert get_project(client, settings, project_id, actor="manager")["my_authority"] == expected


# --------------------------------------------------------------------------- #
# 9.12 — Home's names disclose nothing new.
# --------------------------------------------------------------------------- #


@pytest.fixture
def home_env(env):
    """One person with an attendance followup, so `/home` has a row to name."""
    client, db, settings = env
    person = Person(slug="w5-person", display_name="W5 Person", active=True, sort_order=1)
    db.add(person)
    db.commit()
    db.add(
        AttendanceRecord(
            person_id=person.id,
            shift_date=date.today() - timedelta(days=1),
            status="absent",
            chase_state="needs_chase",
        )
    )
    db.commit()
    return client, db, settings, person


@pytest.mark.parametrize("role", ("admin", "manager", "viewer"))
def test_home_names_match_people_and_add_no_new_column(home_env, role):
    client, _db, settings, person = home_env
    home = data_of(client.get("/api/v1/platform/home", headers=headers(settings, role)), 200)
    item = next(row for row in home["needs_attention"] if row["person_id"] == person.id)
    assert item["person_display_name"] == person.display_name
    assert item["person_slug"] == person.slug
    assert set(item) == {
        "type",
        "attendance_id",
        "person_id",
        "person_slug",
        "person_display_name",
        "shift_date",
        "chase_state",
    }
    # The same two columns the caller can already read from `/people`, which every role
    # with `home: read` also has.
    people = data_of(client.get("/api/v1/platform/people", headers=headers(settings, role)), 200)
    listed = next(row for row in people["items"] if row["id"] == person.id)
    assert (item["person_display_name"], item["person_slug"]) == (
        listed["display_name"],
        listed["slug"],
    )
    for forbidden in ("password", "hash", "username", "must_change_password", "token"):
        assert forbidden not in str(home).lower() or forbidden == "username"


def test_home_names_cost_one_query_not_one_per_row(home_env, db_engine):
    client, db, settings, person = home_env
    extra = Person(slug="w5-person-2", display_name="W5 Person Two", active=True, sort_order=2)
    db.add(extra)
    db.commit()
    for offset in range(1, 4):
        db.add(
            AttendanceRecord(
                person_id=extra.id,
                shift_date=date.today() - timedelta(days=offset + 1),
                status="absent",
                chase_state="needs_chase",
            )
        )
    db.commit()
    with QueryCounter(db_engine) as counter:
        home = data_of(client.get("/api/v1/platform/home", headers=headers(settings, "admin")), 200)
        many = counter.count
    assert len(home["needs_attention"]) == 4
    db.execute(
        AttendanceRecord.__table__.delete().where(AttendanceRecord.person_id == extra.id)
    )
    db.commit()
    with QueryCounter(db_engine) as counter:
        home = data_of(client.get("/api/v1/platform/home", headers=headers(settings, "admin")), 200)
        few = counter.count
    assert len(home["needs_attention"]) == 1
    assert many == few, f"home names went per-row: {many} vs {few}"


# --------------------------------------------------------------------------- #
# The added fields never widen what a read may see.
# --------------------------------------------------------------------------- #


def test_no_added_reference_exposes_a_credential_column(env):
    client, db, settings = env
    project = make_project(client, settings, slug="allowlist")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    bodies = [
        client.get(path, headers=headers(settings, "admin")).text
        for path in (
            PREFIX,
            f"{PREFIX}/{project['id']}",
            f"{PREFIX}/{project['id']}/tasks",
            f"{PREFIX}/{project['id']}/tasks/{task['id']}",
            f"{PREFIX}/{project['id']}/activity",
            f"{PREFIX}/{project['id']}/progress",
            REVIEWS,
        )
    ]
    hash_fragment = db.scalar(select(User.password_hash).where(User.id == viewer_id))[:20]
    for body in bodies:
        for forbidden in ("password_hash", "must_change_password", "write_seq", hash_fragment):
            assert forbidden not in body
