"""W5 plan test row 5: the Reviews queue's `EXPLAIN` gate, on both engines.

This is the one test in the lane that is about *cost*, and the only one that can fail
while every other assertion in the suite passes: a fixed statement **count** is not a
cost bound, and pagination caps the rows returned, not the rows examined. Without
`ix_delivery_tasks_review_queue` (migration `0005`) the queue reads the whole task table
and sorts the matching set; with it, nothing below changes except the plan.

Three rules make the measurement honest:

1. **The statements are the route's own.** A `before_cursor_execute` listener records
   what `GET /api/v1/platform/reviews` actually emits, with its parameters, and those
   exact strings are the ones handed to `EXPLAIN`. A hand-written shape would be a guess
   about the route, and the W5 index work has already been re-run once because a
   hand-written fixture measured nothing (Donatello's round 1).
2. **A representative backlog, then `ANALYZE`.** 100,000 tasks, ~10% `in_review`, over
   200 projects. On a tiny table every plan is a scan and the gate would pass vacuously.
3. **No planner knobs.** Nothing here disables `seqscan` or any other option to force a
   plan: the assertion is that the planner *chooses* the index when it is free to choose.

What is asserted, per the agreed criteria:

| statement | index | sort |
|---|---|---|
| admin page | `ix_delivery_tasks_review_queue`, by exact name | must **not** sort the matching set |
| admin count, manager count, manager page | `ix_delivery_tasks_review_queue` **or** `ix_delivery_tasks_project_status` | unconstrained |

The index name is matched **exactly**, never as a prefix:
`ix_delivery_tasks_review_queue_submitter` starts with the queue index's whole name, so a
substring check would accept the wrong index — and that index cannot serve an unfiltered
page, because its leading column is `submitted_by_user_id`. No plan above may full-scan
`delivery_tasks` (`Seq Scan on delivery_tasks`, or a bare `SCAN delivery_tasks`).

The manager page is deliberately **not** held to the no-sort rule: a manager's rows are
spread across their memberships, and gathering them before ordering is a legitimate plan.
"""

from __future__ import annotations

import random
import re
from datetime import timedelta

import pytest
from sqlalchemy import event, func, insert, select, text

from backend.app.db import utc_now
from backend.app.models import (
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryTask,
    User,
)
from backend.tests.conftest import PASSWORD_HASH
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    env as env,
    headers,
)

REVIEWS = "/api/v1/platform/reviews"

#: Big enough that a scan is visibly the wrong plan. ~10% `in_review` over 200 projects,
#: mirroring the shape Donatello measured the index against.
TASK_COUNT = 100_000
PROJECT_COUNT = 200
IN_REVIEW_EVERY = 10
#: How many of the 200 projects the manager actor holds `kind='manager'` on.
MANAGER_PROJECTS = 100
#: Distinct submitters in the fixture.
SUBMITTER_COUNT = 50
#: The fixture's PRNG seed. Fixed, so the backlog — and therefore the plan — is the same
#: on every run; drawn, so no attribute is a function of the row counter.
SEED = 20261228
#: Insert chunk: one `executemany` per chunk keeps the seed a few seconds on both engines.
CHUNK = 10_000

QUEUE_INDEX = "ix_delivery_tasks_review_queue"
PROJECT_STATUS_INDEX = "ix_delivery_tasks_project_status"
SUBMITTER_INDEX = "ix_delivery_tasks_review_queue_submitter"

#: Index names as the two engines name them in a plan. PostgreSQL writes
#: `Index Scan using <name> on <table>` / `Bitmap Index Scan on <name>`; SQLite writes
#: `SCAN|SEARCH <table> USING [COVERING] INDEX <name>`.
_PG_INDEX = re.compile(
    r"(?:Index Scan using|Index Only Scan using|Bitmap Index Scan on)\s+([A-Za-z0-9_]+)"
)
_SQLITE_INDEX = re.compile(r"USING (?:COVERING )?INDEX ([A-Za-z0-9_]+)")

#: A full scan of the task table, per engine. The SQLite form is deliberately anchored:
#: `SCAN delivery_tasks USING INDEX ...` is an index walk, not a table scan.
_PG_SEQ_SCAN = re.compile(r"Seq Scan on delivery_tasks\b")
_SQLITE_FULL_SCAN = re.compile(r"\bSCAN delivery_tasks\s*$")

#: A sort of the matching set.
_PG_SORT = re.compile(r"\b(?:Incremental Sort|Sort)\b")
_SQLITE_SORT = re.compile(r"USE TEMP B-TREE FOR ORDER BY")


def indexes_used(plan: str, dialect: str) -> set[str]:
    pattern = _PG_INDEX if dialect == "postgresql" else _SQLITE_INDEX
    return set(pattern.findall(plan))


def full_scans_tasks(plan: str, dialect: str) -> bool:
    if dialect == "postgresql":
        return bool(_PG_SEQ_SCAN.search(plan))
    return any(_SQLITE_FULL_SCAN.search(line.strip()) for line in plan.splitlines())


def sorts(plan: str, dialect: str) -> bool:
    pattern = _PG_SORT if dialect == "postgresql" else _SQLITE_SORT
    return bool(pattern.search(plan))


# --------------------------------------------------------------------------- #
# The backlog.
# --------------------------------------------------------------------------- #


def _seed_backlog(db) -> None:
    """Bulk-insert the backlog, then `ANALYZE`.

    **The project, the assignee and the submitter are PRNG draws, not functions of the
    row counter** (r1 minor). Index arithmetic looked independent and was not: with
    `in_review` on every tenth row, `project_ids[(index * 7) % 200]` has `gcd(70, 200) = 10`
    and so reached only 20 of the 200 projects, and `(index * 13) % 50` only 5 of the 50
    submitters — the whole `in_review` set sat in a tenth of the table's projects, which is
    the same class of correlated fixture that voided round 1 of the index work. A seeded
    `random.Random` cannot correlate with a stride by construction, and the spread is
    asserted in the fixture rather than argued for here.

    The status itself stays the deterministic `index % 10`, so the `in_review` share is
    exactly 10 % rather than approximately it, and `submitted_at` keeps a strictly
    decreasing offset, because the queue's total order is what the index exists for.
    """
    rng = random.Random(SEED)
    now = utc_now()
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        now = now.replace(tzinfo=None)

    db.execute(
        insert(User),
        [
            {
                "username": f"seed{index}",
                "display_name": f"Seed {index}",
                "role": "viewer",
                "password_hash": PASSWORD_HASH,
                "active": True,
                "must_change_password": False,
            }
            for index in range(50)
        ],
    )
    db.flush()
    seed_ids = db.scalars(select(User.id).where(User.username.like("seed%"))).all()
    owner = db.scalar(select(User.id).where(User.username == "admin"))

    db.execute(
        insert(DeliveryProject),
        [
            {
                "slug": f"seed-{index}",
                "name": f"Seed {index}",
                "description": "",
                "status": "active",
                "created_by_user_id": owner,
                "version": 1,
                "write_seq": 0,
                "created_at": now,
                "updated_at": now,
            }
            for index in range(PROJECT_COUNT)
        ],
    )
    db.flush()
    project_ids = db.scalars(
        select(DeliveryProject.id).where(DeliveryProject.slug.like("seed-%")).order_by(DeliveryProject.id)
    ).all()
    assert len(project_ids) == PROJECT_COUNT

    manager_id = db.scalar(select(User.id).where(User.username == "manager"))
    db.execute(
        insert(DeliveryProjectMember),
        [
            {
                "project_id": project_id,
                "user_id": manager_id,
                # A manager-kind row on the first half, an ordinary member row on the
                # rest: the outer join then finds a row either way and only `kind`
                # decides authority, which is the predicate under test.
                "kind": "manager" if position < MANAGER_PROJECTS else "member",
                "added_by_user_id": owner,
                "version": 1,
                "created_at": now,
                "updated_at": now,
            }
            for position, project_id in enumerate(project_ids)
        ],
    )
    db.flush()

    for start in range(0, TASK_COUNT, CHUNK):
        rows = []
        for index in range(start, min(start + CHUNK, TASK_COUNT)):
            in_review = index % IN_REVIEW_EVERY == 0
            rows.append(
                {
                    "project_id": rng.choice(project_ids),
                    "milestone_id": None,
                    "title": f"Task {index}",
                    "description": "",
                    "weight": (index % 5) + 1,
                    "committed": True,
                    "assignee_user_id": rng.choice(seed_ids),
                    "status": "in_review" if in_review else "in_progress",
                    "submitted_by_user_id": rng.choice(seed_ids) if in_review else None,
                    # Spread over the two weeks before `now`, so every age bucket is
                    # populated and the median is not a single repeated value.
                    "submitted_at": now - timedelta(seconds=index * 12) if in_review else None,
                    "accepted_by_user_id": None,
                    "accepted_at": None,
                    "reopen_count": index % 3,
                    "version": 1,
                    "created_at": now,
                    "updated_at": now,
                }
            )
        db.execute(insert(DeliveryTask), rows)
    db.commit()

    # Without statistics the planner has no reason to prefer anything, so the gate would
    # be measuring a default rather than a decision.
    db.execute(text("ANALYZE"))
    db.commit()


class StatementCapture:
    """Every statement a request emits, with the parameters it was executed with."""

    def __init__(self, engine):
        self.engine = engine
        self.calls: list[tuple[str, object]] = []

    def _hook(self, _conn, _cursor, statement, parameters, *_args, **_kwargs):
        self.calls.append((statement, parameters))

    def __enter__(self):
        self.calls.clear()
        event.listen(self.engine, "before_cursor_execute", self._hook)
        return self

    def __exit__(self, *_exc):
        event.remove(self.engine, "before_cursor_execute", self._hook)
        return False


def _normalized(statement: str) -> str:
    return " ".join(statement.split())


def classify(statement: str) -> str | None:
    """Which of the queue's statements this is: `page`, `count`, or not one of them.

    Matched on shape, not on position, so a reordering inside the route cannot silently
    retarget an assertion. The queue's other four statements — the summary aggregate, the
    median lookup and the two submitter statements — are captured and reported but not
    gated: `_submitters` deliberately drops the submitter filter, so by construction it
    reads the whole authorized set.
    """
    sql = _normalized(statement)
    if not sql.startswith("SELECT"):
        return None
    if " FROM delivery_tasks " not in sql:
        return None
    if sql.startswith("SELECT count(*) AS count_1 FROM delivery_tasks") and "DISTINCT" not in sql:
        return "count"
    if "delivery_projects.slug" in sql and "ORDER BY" in sql and "LIMIT" in sql:
        return "page"
    return None


def explain(db, statement: str, parameters, dialect: str) -> str:
    """`EXPLAIN` the captured statement **with its captured parameters**.

    The parameters matter on PostgreSQL: the queue's `status` comparison is an inlined SQL
    literal precisely so the planner can see it, and the remaining binds have to carry
    their real values for the row estimates to be the ones the route gets.
    """
    prefix = "EXPLAIN (ANALYZE, BUFFERS) " if dialect == "postgresql" else "EXPLAIN QUERY PLAN "
    rows = db.connection().exec_driver_sql(prefix + statement, parameters).all()
    if dialect == "postgresql":
        return "\n".join(str(row[0]) for row in rows)
    # (id, parent, notused, detail) — the detail column is the readable plan.
    return "\n".join(str(row[-1]) for row in rows)


@pytest.fixture
def backlog(env):
    """One seeded backlog, shared by every assertion in the single test below.

    `db_engine` is function-scoped (it truncates PostgreSQL per test), so a second test
    would mean a second 100,000-row seed. Everything the gate asserts therefore lives in
    one test.
    """
    client, db, settings = env
    _seed_backlog(db)
    assert db.scalar(select(func.count()).select_from(DeliveryTask)) == TASK_COUNT

    reviewing = DeliveryTask.status == "in_review"
    in_review, projects, submitters = db.execute(
        select(
            func.count(),
            func.count(func.distinct(DeliveryTask.project_id)),
            func.count(func.distinct(DeliveryTask.submitted_by_user_id)),
        ).where(reviewing)
    ).one()
    assert in_review == TASK_COUNT // IN_REVIEW_EVERY
    # **The spread is asserted, not assumed.** A backlog whose `in_review` rows sit in a
    # fraction of the projects is not the shape the index is for, and a plan measured on
    # one says nothing about production — the r1 fixture reached 20 projects and 5
    # submitters and still passed the gate.
    assert projects == PROJECT_COUNT, f"in_review rows cover only {projects} projects"
    assert submitters == SUBMITTER_COUNT, f"in_review rows have only {submitters} submitters"

    # And the manager's authorized slice is spread too: their 100 manager-kind projects all
    # carry waiting work, so their page is a real cross-project queue rather than one
    # project's worth of rows.
    manager_projects = db.scalar(
        select(func.count(func.distinct(DeliveryTask.project_id)))
        .select_from(DeliveryTask)
        .join(DeliveryProjectMember, DeliveryProjectMember.project_id == DeliveryTask.project_id)
        .where(
            reviewing,
            DeliveryProjectMember.user_id
            == select(User.id).where(User.username == "manager").scalar_subquery(),
            DeliveryProjectMember.kind == "manager",
        )
    )
    assert manager_projects == MANAGER_PROJECTS, manager_projects
    return client, db, settings


def _capture_plans(client, db, settings, actor: str, dialect: str) -> dict[str, str]:
    """Drive the real route as `actor` and `EXPLAIN` the statements it emitted."""
    engine = db.get_bind()
    with StatementCapture(engine) as capture:
        response = client.get(REVIEWS, headers=headers(settings, actor))
    assert response.status_code == 200, response.text
    payload = response.json()["data"]
    # A plan over an empty result set proves nothing; this is the assertion that keeps the
    # fixture honest, and it is the one round 1 of the index work did not have.
    assert payload["total"] > 0, f"{actor} matched no rows"
    assert payload["items"], f"{actor} got an empty page"

    plans: dict[str, str] = {}
    for statement, parameters in capture.calls:
        kind = classify(statement)
        if kind is None:
            continue
        plans[kind] = explain(db, statement, parameters, dialect)
    assert set(plans) == {"page", "count"}, sorted(plans)
    return plans


def test_the_reviews_queue_uses_the_partial_index_on_a_real_backlog(backlog, capsys):
    client, db, settings = backlog
    dialect = db.get_bind().dialect.name

    admin = _capture_plans(client, db, settings, "admin", dialect)
    manager = _capture_plans(client, db, settings, "manager", dialect)

    # Printed, not written: the committed test writes no files. `-s` surfaces these for a
    # one-off capture into the receipts.
    for actor, plans in (("admin", admin), ("manager", manager)):
        for kind, plan in plans.items():
            print(f"\n===== {dialect} / {actor} / {kind} =====\n{plan}")

    # 1. The admin page — the shape the index exists for — must walk the queue index, by
    #    its **exact** name, and must not sort the matching set.
    page_indexes = indexes_used(admin["page"], dialect)
    assert QUEUE_INDEX in page_indexes, (page_indexes, admin["page"])
    assert SUBMITTER_INDEX not in page_indexes, "a prefix match on the wrong index"
    assert not sorts(admin["page"], dialect), admin["page"]

    # 2. The other three may use either index: both answer the shape, and which one the
    #    planner picks is its business.
    allowed = {QUEUE_INDEX, PROJECT_STATUS_INDEX}
    for label, plan in (
        ("admin count", admin["count"]),
        ("manager count", manager["count"]),
        ("manager page", manager["page"]),
    ):
        assert indexes_used(plan, dialect) & allowed, (label, plan)

    # 3. None of the four may read the whole task table.
    for label, plan in (
        ("admin page", admin["page"]),
        ("admin count", admin["count"]),
        ("manager count", manager["count"]),
        ("manager page", manager["page"]),
    ):
        assert not full_scans_tasks(plan, dialect), (label, plan)
