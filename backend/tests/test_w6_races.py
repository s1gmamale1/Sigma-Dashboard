"""W6 row 2b: two genuinely concurrent identical uploads under one `Idempotency-Key`.

Exactly **one** revision, one **201** and one replay, one `platform_idempotency_keys`
row, `version` bumped once.

Both lanes park at a bounded `threading.Barrier` **before `lock_users`** — after each has
rolled back its authorization read, before the runner's first locking statement — because
that is the only interleaving that exercises the in-transaction receipt recheck and the
`(user_id, key)` UNIQUE: both lanes pass the *pre-lock* lookup before either commits.

**§12.2's rules apply here.** A `BrokenBarrierError`, any `wait`/`join` timeout, or a lane
with no `lane.finished` record **fails** the test — a broken barrier proves neither
serialization nor completion, so it can never be read as "serialized and correct". Every
assertion is made against the checkpoint log, never against elapsed time. The barrier is
still `abort()`-ed in a `finally` so a failing test cannot hang; that abort is cleanup,
never a result. Threads are `daemon=True` and every `wait`/`join` carries a timeout.

On PostgreSQL the two lanes hold two sessions on the same database. On SQLite they
serialize on the engine write lock *after* the barrier, and that serialization is asserted
from the checkpoint log as the outcome rather than skipped or inferred from an abort.
"""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import func, select

from backend.app.models import (
    DeliveryDocument,
    DeliveryDocumentRevision,
    IdempotencyRecord,
    User,
)
from backend.app.platform.delivery import concurrency
from backend.app.platform.documents import routes as documents_routes
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    file_env as file_env,
    make_project,
)
from backend.tests.test_w6_documents_api import multipart, upload_headers

BARRIER_TIMEOUT = 10.0
JOIN_TIMEOUT = 30.0

#: The route template the upload's receipt is stored under, so the project create's own
#: receipt is not counted as one of this test's.
UPLOAD_ROUTE = f"{PREFIX}/{{project_id}}/documents"

#: Which lane a worker thread belongs to is read off a header the test adds. It changes
#: nothing the fingerprint covers (method, route template, path params, body), so the two
#: requests stay byte-identical as far as idempotency is concerned.
LANE_HEADER = "X-Test-Lane"


class CheckpointLog:
    """`(lane, event, monotonic_ns)`, mutex-protected. Every assertion reads this."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.entries: list[tuple[str, str, int]] = []

    def record(self, lane: str, event: str) -> None:
        with self._lock:
            self.entries.append((lane, event, time.monotonic_ns()))

    def events(self, lane: str) -> list[str]:
        with self._lock:
            return [event for name, event, _ in self.entries if name == lane]

    def order(self, event: str) -> list[str]:
        with self._lock:
            return [name for name, candidate, _ in self.entries if candidate == event]

    def finished(self) -> dict[str, str]:
        with self._lock:
            return {
                name: event.partition("(")[2].rstrip(")")
                for name, event, _ in self.entries
                if event.startswith("lane.finished")
            }


@pytest.fixture
def race_env(file_env):
    """A project on a real shared database, with a fresh session per request."""
    client, factory, settings = file_env
    project = make_project(client, settings, "admin", slug="race")
    return client, factory, settings, project["id"]


def test_row2b_two_concurrent_identical_uploads_create_one_revision(race_env, monkeypatch):
    client, factory, settings, pid = race_env
    log = CheckpointLog()
    barrier = threading.Barrier(2)
    lanes: dict[int, str] = {}
    real_lock_users = concurrency.lock_users
    real_run_write = documents_routes.run_write

    def hooked_run_write(**kwargs):
        """Registers the lane on the thread that will take the locks.

        `run_write` and `lock_users` are one synchronous call stack, so the thread that
        enters here is the thread that reaches position 1 — which the request thread is
        not, because `_store_document` is handed to the threadpool.
        """
        lane = kwargs["request"].headers.get(LANE_HEADER)
        if lane is not None:
            lanes[threading.get_ident()] = lane
        return real_run_write(**kwargs)

    monkeypatch.setattr(documents_routes, "run_write", hooked_run_write)

    def hooked_lock_users(db, user_ids, *, mode="share"):
        """Position 1 of the lock order, hooked on its way in.

        The barrier sits *before* the first locking statement and after `_attempt_write`'s
        opening `db.rollback()`, which is a point both engines reach — so this arm never
        depends on an interleaving SQLite cannot give. One wait per lane: a contention
        retry calls this again, and a second wait would deadlock against a barrier
        nobody else is entering.
        """
        lane = lanes.get(threading.get_ident())
        if lane is not None and "barrier.entered" not in log.events(lane):
            log.record(lane, "auth.read_rolled_back")
            log.record(lane, "barrier.entered")
            barrier.wait(timeout=BARRIER_TIMEOUT)
        result = real_lock_users(db, user_ids, mode=mode)
        if lane is not None:
            log.record(lane, "write.locks_acquired")
        return result

    monkeypatch.setattr(concurrency, "lock_users", hooked_lock_users)

    body, content_type = multipart(
        b"concurrent bytes", filename="race.txt", media_type="text/plain", title="Race"
    )
    results: dict[str, object] = {}

    def run(lane: str):
        sent = upload_headers(settings, "admin", content_type=content_type, key="one-key")
        sent[LANE_HEADER] = lane
        try:
            response = client.post(f"{PREFIX}/{pid}/documents", content=body, headers=sent)
            results[lane] = response
            log.record(lane, f"lane.finished({response.status_code})")
        except BaseException as exc:  # noqa: BLE001 - recorded, then asserted on
            results[lane] = exc
            log.record(lane, f"lane.finished({type(exc).__name__})")

    threads = [
        threading.Thread(target=run, args=(name,), daemon=True) for name in ("a", "b")
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=JOIN_TIMEOUT)
            assert not thread.is_alive(), "a lane never finished"
    finally:
        barrier.abort()

    # §12.2: a broken barrier is a failure, not evidence.
    finished = log.finished()
    assert set(finished) == {"a", "b"}, finished
    for lane in ("a", "b"):
        assert not isinstance(results[lane], BaseException), results[lane]
        assert "BrokenBarrierError" not in finished[lane], finished
        assert "barrier.entered" in log.events(lane), log.events(lane)
        assert "write.locks_acquired" in log.events(lane), log.events(lane)

    statuses = sorted(int(value) for value in finished.values())
    assert statuses == [200, 201] or statuses == [201, 201], finished
    replayed = [
        lane for lane in ("a", "b") if results[lane].headers.get("Idempotency-Replayed") == "true"
    ]
    assert len(replayed) == 1, {lane: dict(results[lane].headers) for lane in ("a", "b")}
    winner = next(lane for lane in ("a", "b") if lane not in replayed)
    assert results[winner].status_code == 201
    assert results[replayed[0]].status_code == 201, "a replay carries the original status"
    assert results[replayed[0]].headers["ETag"] == results[winner].headers["ETag"] == '"1"'
    # Semantically identical JSON, never byte-identical: the receipt is serialized with
    # `sort_keys=True` while the original preserves insertion order (§10).
    assert results[replayed[0]].json() == results[winner].json()

    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocument)) == 1
        assert db.scalar(select(func.count()).select_from(DeliveryDocumentRevision)) == 1
        assert (
            db.scalar(
                select(func.count())
                .select_from(IdempotencyRecord)
                .where(IdempotencyRecord.route == UPLOAD_ROUTE)
            )
            == 1
        )
        document = db.scalars(select(DeliveryDocument)).one()
        assert document.version == 1, "version bumped once — a create inserts at 1"

    # Both lanes were inside before either locked, which is the interleaving under test;
    # the lock order itself is asserted from the log rather than from the clock.
    assert log.order("barrier.entered") in (["a", "b"], ["b", "a"])
    locks = log.order("write.locks_acquired")
    assert len(locks) >= 2, locks
    entered_count = len(log.order("barrier.entered"))
    assert entered_count == 2, log.entries


def test_row2b_two_different_keys_really_do_create_two_revisions(race_env):
    """The control case: without the shared key the same bytes are two requests, so a
    passing race above cannot be "concurrency silently collapsed everything"."""
    client, factory, settings, pid = race_env
    body, content_type = multipart(
        b"concurrent bytes", filename="race.txt", media_type="text/plain", title="Race"
    )
    for key in ("key-one", "key-two"):
        response = client.post(
            f"{PREFIX}/{pid}/documents",
            content=body,
            headers=upload_headers(settings, "admin", content_type=content_type, key=key),
        )
        assert response.status_code == 201, response.text
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocument)) == 2
        assert (
            db.scalar(
                select(func.count())
                .select_from(IdempotencyRecord)
                .where(IdempotencyRecord.route == UPLOAD_ROUTE)
            )
            == 2
        )


def test_an_idempotency_key_cannot_replay_across_accounts(race_env):
    """Scope is user + method + route template + path params + body hash, so the same key
    from another account is a different request and never a replay."""
    client, factory, settings, pid = race_env
    with factory() as db:
        admin2 = db.scalar(select(User.id).where(User.username == "admin2"))
        assert admin2 is not None
    body, content_type = multipart(
        b"shared", filename="s.txt", media_type="text/plain", title="Shared"
    )
    first = client.post(
        f"{PREFIX}/{pid}/documents",
        content=body,
        headers=upload_headers(settings, "admin", content_type=content_type, key="shared"),
    )
    assert first.status_code == 201, first.text
    second = client.post(
        f"{PREFIX}/{pid}/documents",
        content=body,
        headers=upload_headers(settings, "admin2", content_type=content_type, key="shared"),
    )
    assert second.status_code == 201, second.text
    assert second.headers.get("Idempotency-Replayed") is None
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocument)) == 2
