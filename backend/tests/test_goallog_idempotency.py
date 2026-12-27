"""Built: sequential GoalLog retries through the service and both Viper auth forms."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import Goal, GoalLog
from backend.app.schemas import ViperGoalUpsert
from backend.app.services import upsert_goal
from backend.tests.conftest import VIPER_TOKEN, assert_envelope


@pytest.fixture(params=["service", "viper-header", "viper-bearer"])
def submit_goal(request, db_engine):
    if request.param == "service":
        def submit(payload):
            with Session(db_engine, autoflush=False) as db:
                goal = upsert_goal(db, ViperGoalUpsert(**payload))
                db.commit()
                return {
                    "id": goal.id,
                    "title": goal.title,
                    "progress_percent": goal.progress_percent,
                }
    else:
        client, _ = request.getfixturevalue("viper_client")
        headers = (
            {"X-Viper-Token": VIPER_TOKEN}
            if request.param == "viper-header"
            else {"Authorization": f"Bearer {VIPER_TOKEN}"}
        )

        def submit(payload):
            response = client.post("/api/v1/viper/goal", json=payload, headers=headers)
            return assert_envelope(response, 200)["data"]

    return submit


def payload(progress_log="First milestone", **overrides):
    return {
        "slug": "idempotent-goal",
        "title": "Synthetic goal",
        "progress_log": progress_log,
        **overrides,
    }


def logs(db_engine, goal_id):
    with Session(db_engine) as db:
        return list(db.execute(
            select(GoalLog.id, GoalLog.body, GoalLog.created_at)
            .where(GoalLog.goal_id == goal_id)
            .order_by(GoalLog.id)
        ))


def test_duplicate_distinct_update_and_second_resend(submit_goal, db_engine):
    first = submit_goal(payload())
    original = logs(db_engine, first["id"])
    assert len(original) == 1
    assert original[0].body == "First milestone"
    assert submit_goal(payload())["id"] == first["id"]
    assert logs(db_engine, first["id"]) == original

    second = payload("Second milestone", progress_percent=50)
    assert submit_goal(second)["progress_percent"] == 50
    updated = logs(db_engine, first["id"])
    assert [row.body for row in updated] == ["First milestone", "Second milestone"]
    assert submit_goal(second)["id"] == first["id"]
    assert logs(db_engine, first["id"]) == updated
    with Session(db_engine) as db:
        assert len(list(db.scalars(select(Goal).where(Goal.slug == "idempotent-goal")))) == 1


def test_normalizes_whitespace_on_insert_and_resend(submit_goal, db_engine):
    goal = submit_goal(payload(" \tFirst\n milestone\r\n"))
    original = logs(db_engine, goal["id"])
    assert [row.body for row in original] == ["First milestone"]
    submit_goal(payload("First  \t milestone\u00a0"))
    assert logs(db_engine, goal["id"]) == original


@pytest.mark.parametrize("blank", [None, "", "   ", "\t\n\r", "\u00a0\u2003"])
def test_blank_progress_creates_no_logs(submit_goal, db_engine, blank):
    goal = submit_goal(payload(blank))
    assert submit_goal(payload(blank))["id"] == goal["id"]
    assert logs(db_engine, goal["id"]) == []


def test_omitted_progress_keeps_existing_history(submit_goal, db_engine):
    goal = submit_goal(payload())
    original = logs(db_engine, goal["id"])
    update = payload()
    del update["progress_log"]
    submit_goal(update)
    submit_goal(payload("\t "))
    assert logs(db_engine, goal["id"]) == original


def test_duplicate_body_is_scoped_to_goal(submit_goal, db_engine):
    first = submit_goal(payload())
    second = submit_goal(payload(slug="another-goal"))
    assert first["id"] != second["id"]
    assert [row.body for row in logs(db_engine, first["id"])] == ["First milestone"]
    assert [row.body for row in logs(db_engine, second["id"])] == ["First milestone"]


def test_resending_older_body_appends_again(submit_goal, db_engine):
    """A, B, A is three real updates: dedupe only compares the latest log, so coming back
    to an earlier body records that it happened again instead of swallowing it."""
    goal = submit_goal(payload())
    submit_goal(payload("Second milestone"))
    original = logs(db_engine, goal["id"])
    assert [row.body for row in original] == ["First milestone", "Second milestone"]
    submit_goal(payload())
    appended = logs(db_engine, goal["id"])
    assert [row.body for row in appended] == ["First milestone", "Second milestone", "First milestone"]
    assert appended[:2] == original


def test_matches_legacy_whitespace_without_rewriting_history(submit_goal, db_engine):
    goal = submit_goal(payload(None))
    with Session(db_engine) as db:
        db.add(GoalLog(goal_id=goal["id"], body="  First\n\t milestone  "))
        db.commit()
    original = logs(db_engine, goal["id"])
    submit_goal(payload())
    assert logs(db_engine, goal["id"]) == original


def test_duplicate_log_still_updates_goal_fields(submit_goal, db_engine):
    goal = submit_goal(payload())
    original = logs(db_engine, goal["id"])
    changed = submit_goal(payload(title="Updated title", progress_percent=75))
    assert changed["title"] == "Updated title"
    assert changed["progress_percent"] == 75
    assert logs(db_engine, goal["id"]) == original
    with Session(db_engine) as db:
        stored = db.get(Goal, goal["id"])
        assert stored.title == "Updated title"
        assert stored.progress_percent == 75


def test_service_retries_before_commit_with_autoflush_disabled(db_engine):
    with Session(db_engine, autoflush=False) as db:
        first = upsert_goal(db, ViperGoalUpsert(**payload()))
        second = upsert_goal(db, ViperGoalUpsert(**payload()))
        assert first.id == second.id
        assert list(db.scalars(select(GoalLog.body))) == ["First milestone"]
        db.rollback()
        assert list(db.scalars(select(GoalLog.body))) == []
        assert list(db.scalars(select(Goal))) == []


def test_upsert_goal_locks_goal_row_for_update(db_engine):
    """Existing-goal resend must emit FOR UPDATE on goals before checking goal_logs."""
    from sqlalchemy import event

    with Session(db_engine) as db:
        upsert_goal(db, ViperGoalUpsert(**payload(None)))
        db.commit()

    statements: list[str] = []

    def _record(_conn, _cursor, statement, _params, _ctx, _execmany):
        statements.append(statement)

    event.listen(db_engine, "before_cursor_execute", _record)
    try:
        with Session(db_engine) as db:
            upsert_goal(db, ViperGoalUpsert(**payload()))
            db.commit()
    finally:
        event.remove(db_engine, "before_cursor_execute", _record)

    goal_selects = [s for s in statements if "FROM goals" in s]
    log_selects = [s for s in statements if "FROM goal_logs" in s]
    assert goal_selects and log_selects
    assert statements.index(goal_selects[0]) < statements.index(log_selects[0])
    if db_engine.dialect.name == "postgresql":
        assert "FOR UPDATE" in goal_selects[0].upper()


def test_concurrent_resends_create_single_log_on_postgres(db_engine):
    """Two overlapping identical progress_log-only resends serialize on Goal FOR UPDATE."""
    if db_engine.dialect.name != "postgresql":
        pytest.skip("Row-level FOR UPDATE concurrency requires PostgreSQL")

    import threading

    with Session(db_engine) as db:
        seeded = upsert_goal(db, ViperGoalUpsert(**payload(None)))
        goal_id = seeded.id
        db.commit()

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def _worker():
        try:
            with Session(db_engine) as db:
                barrier.wait(timeout=5)
                upsert_goal(db, ViperGoalUpsert(**payload("Concurrent milestone")))
                db.commit()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=15)

    assert not errors, errors
    assert [row.body for row in logs(db_engine, goal_id)] == ["Concurrent milestone"]
