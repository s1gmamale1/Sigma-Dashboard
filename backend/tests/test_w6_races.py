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

**Commits, not counts.** Every arm records each insert as it is flushed and both sides of
every `COMMIT` (`write.flushed(...)`, `write.commit_issued`, `write.committed`), so "one
revision row and one receipt" is attributed to the lane that wrote them rather than
counted at the end — a `COUNT(*)` of 1 cannot tell a winner from a lane that never ran.
And where an arm claims one lane was *held back* by another's lock, the held statement is
issued while the other is parked and proved still uncommitted before the park is released,
because releasing first makes "it landed afterwards" indistinguishable from the scheduler
having simply run it later.
"""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from backend.app.db import utc_now
from backend.app.models import (
    AuditLog,
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
    IdempotencyRecord,
    User,
)
from backend.app.platform.delivery import concurrency
from backend.app.platform.documents import routes as documents_routes
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    envelope,
    file_env as file_env,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import (
    create_document,
    multipart,
    upload_headers,
    upload_revision,
)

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


def test_row2b_two_concurrent_identical_uploads_create_one_revision(race_env, lane_hooks):
    """One revision, one receipt, **attributed to one lane by its own commit** (I9).

    Round 2 asserted the end state (one document, one revision, one receipt row) and the
    checkpoint counts. Neither says *which* lane wrote those rows, and the end state is
    equally consistent with the second lane having written nothing because it never ran.
    This arm now records every insert as it is flushed and the commit on either side of
    the `COMMIT`, and asserts the ordering §10 requires from those records: the loser
    wrote no revision and no receipt, and it replayed (or, had the unique insert lost the
    race the other way, answered 409) only after the winner's commit was issued.
    """
    client, factory, settings, pid = race_env
    log = CheckpointLog()
    barrier = threading.Barrier(2)
    # The barrier sits *before* `lock_users` (position 1) and after `_attempt_write`'s
    # opening `db.rollback()` — a point both engines reach, so this arm never depends on
    # an interleaving SQLite cannot give, and both lanes are past the *pre-lock* receipt
    # lookup before either commits, which is what exercises the in-transaction recheck.
    lane_hooks(log, barrier, "pre_lock")

    body, content_type = multipart(
        b"concurrent bytes", filename="race.txt", media_type="text/plain", title="Race"
    )
    results: dict[str, object] = {}

    def call(lane: str):
        sent = upload_headers(settings, "admin", content_type=content_type, key="one-key")
        sent[LANE_HEADER] = lane
        return client.post(f"{PREFIX}/{pid}/documents", content=body, headers=sent)

    threads = [
        threading.Thread(
            target=_run_lane,
            args=(log, results, lane, lambda lane=lane: call(lane)),
            daemon=True,
        )
        for lane in ("a", "b")
    ]
    _join(threads, log, barrier)
    # §12.2: a broken barrier is a failure, not evidence.
    finished = _assert_lanes_clean(log, results, ("a", "b"))
    for lane in ("a", "b"):
        assert "write.locks_acquired" in log.events(lane), log.events(lane)

    statuses = sorted(int(value) for value in finished.values())
    assert statuses == [200, 201] or statuses == [201, 201], finished
    replayed = [
        lane for lane in ("a", "b") if results[lane].headers.get("Idempotency-Replayed") == "true"
    ]
    assert len(replayed) == 1, {lane: dict(results[lane].headers) for lane in ("a", "b")}
    loser = replayed[0]
    winner = next(lane for lane in ("a", "b") if lane != loser)
    assert results[winner].status_code == 201
    assert results[loser].status_code == 201, "a replay carries the original status"
    assert results[loser].headers["ETag"] == results[winner].headers["ETag"] == '"1"'
    # Semantically identical JSON, never byte-identical: the receipt is serialized with
    # `sort_keys=True` while the original preserves insertion order (§10).
    assert results[loser].json() == results[winner].json()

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

    # Both lanes were inside before either locked, which is the interleaving under test.
    assert log.order("barrier.entered") in (["a", "b"], ["b", "a"])
    assert len(log.order("barrier.entered")) == 2, log.entries

    # --- The commits, not the checkpoint counts (I9) --------------------------------
    #
    # The winner's transaction is the one that inserted the aggregate; the loser's wrote
    # neither the revision nor the receipt, which is the row-level statement of "exactly
    # one revision, one receipt" that a `COUNT(*)` cannot make.
    assert {
        "DeliveryDocument",
        "DeliveryDocumentRevision",
        "DeliveryDocumentRevisionContent",
        "IdempotencyRecord",
        "AuditLog",
    } == _flushed(log, winner), log.entries
    # Exact, not an exclusion list: the loser's transaction inserted **nothing**, and it
    # is the only other lane — so "one revision row, one receipt" is attributed rather
    # than counted. (The loser did reach the write transaction: `_assert_lanes_clean`
    # plus the `write.locks_acquired` check above are what rule out "it never ran".)
    assert {lane for lane in ("a", "b") if _flushed(log, lane)} == {winner}, log.entries
    assert "write.committed" in log.events(winner), log.entries
    # Against `write.commit_issued`, never `write.committed`: a lane blocked on the
    # winner's transaction unblocks at the same instant `after_commit` fires, so the two
    # Python timestamps would be a scheduling coin toss. `commit_issued` is taken before
    # the `COMMIT` is sent, so anything recorded after it genuinely followed the write.
    assert _strictly_before(
        log, (winner, "write.commit_issued"), (loser, f"lane.finished({finished[loser]})")
    ), log.entries

    if _dialect(factory) == "sqlite":
        # Explicit serialization: there are no row locks here, so the two write
        # transactions cannot overlap at all — the loser's own first locking statement
        # (the no-op `UPDATE users`) could not complete until the winner's transaction
        # was gone, and the loser then re-read the receipt and replayed.
        assert _strictly_before(
            log, (winner, "write.commit_issued"), (loser, "write.locks_acquired")
        ), log.entries
        assert log.order("write.committed")[0] == winner, log.entries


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


# --------------------------------------------------------------------------- #
# §12.2 — the shared barrier machinery, reused by every arm below
# --------------------------------------------------------------------------- #


class LaneHooks:
    """Lane registration, the barrier position and the four write checkpoints.

    One object so every arm records the *same* events in the same places. The round-1
    review's finding was that the only race in this file counted checkpoints without
    recording commits; `write.perform_done`, `write.commit_issued` and `write.committed`
    are recorded here, the last two from SQLAlchemy's own `before_commit`/`after_commit`,
    so "it committed" is the engine saying so rather than the test inferring it from a
    status code. Orderings against a lane that was *blocked* are asserted against
    `write.commit_issued`, because a blocked statement unblocks at the same instant
    `after_commit` fires and the two Python timestamps are then a scheduling race.
    """

    #: Where the barrier sits. `pre_lock` is before `lock_users` (position 1, which every
    #: engine reaches); `post_perform` is inside `lock_credential` (position 4, after
    #: `perform` and while positions 1-3 are still held).
    POSITIONS = ("pre_lock", "post_perform")

    def __init__(
        self,
        log: CheckpointLog,
        barrier: threading.Barrier,
        position: str,
        *,
        gate: threading.Event | None = None,
    ) -> None:
        assert position in self.POSITIONS, position
        self.log = log
        self.barrier = barrier
        self.position = position
        #: A second, bounded handshake the parked lane waits on **after** the barrier.
        #: Not a sleep: the late-revocation arms use it so the revoking statement is
        #: provably in flight before the write is allowed to commit, which is the
        #: difference between "the revocation landed afterwards" and "the lock held it".
        self.gate = gate
        self.lanes: dict[int, str] = {}

    def lane(self) -> str | None:
        return self.lanes.get(threading.get_ident())

    #: Set by `install` so the fixture can take the global `Session` listeners off
    #: again: a leaked listener would record checkpoints for every later test.
    _listener = None

    def install(self, monkeypatch) -> None:
        real_run_write = documents_routes.run_write
        real_lock_users = concurrency.lock_users
        real_lock_credential = concurrency.lock_credential

        def hooked_run_write(**kwargs):
            lane = kwargs["request"].headers.get(LANE_HEADER)
            if lane is not None:
                self.lanes[threading.get_ident()] = lane
            return real_run_write(**kwargs)

        def hooked_lock_users(db, user_ids, *, mode="share"):
            lane = self.lane()
            if lane is not None:
                self.log.record(lane, "auth.read_rolled_back")
                if self.position == "pre_lock":
                    self._park(lane)
            result = real_lock_users(db, user_ids, mode=mode)
            if lane is not None:
                self.log.record(lane, "write.locks_acquired")
            return result

        def hooked_lock_credential(db, credential):
            lane = self.lane()
            if lane is not None:
                self.log.record(lane, "write.perform_done")
                if self.position == "post_perform":
                    self._park(lane)
            return real_lock_credential(db, credential)

        monkeypatch.setattr(documents_routes, "run_write", hooked_run_write)
        monkeypatch.setattr(concurrency, "lock_users", hooked_lock_users)
        monkeypatch.setattr(concurrency, "lock_credential", hooked_lock_credential)

        def before_commit(session):
            lane = self.lane()
            if lane is not None:
                self.log.record(lane, "write.commit_issued")

        def after_commit(session):
            lane = self.lane()
            if lane is not None:
                self.log.record(lane, "write.committed")

        def after_flush(session, _flush_context):
            """**Which rows** this lane's transaction wrote, not just that it committed.

            `session.new` is still populated in `after_flush` (the session's state is
            swept afterwards), so this attributes each insert to the lane that made it —
            which is what turns "exactly one revision row exists" into "exactly one lane
            wrote one". Counting rows at the end cannot tell a winner from a loser.
            """
            lane = self.lane()
            if lane is None:
                return
            inserted = sorted({type(obj).__name__ for obj in session.new})
            if inserted:
                self.log.record(lane, f"write.flushed({','.join(inserted)})")

        event.listen(Session, "before_commit", before_commit)
        event.listen(Session, "after_commit", after_commit)
        event.listen(Session, "after_flush", after_flush)
        self._listener = (before_commit, after_commit, after_flush)

    def remove(self) -> None:
        if self._listener is not None:
            before_commit, after_commit, after_flush = self._listener
            event.remove(Session, "before_commit", before_commit)
            event.remove(Session, "after_commit", after_commit)
            event.remove(Session, "after_flush", after_flush)
            self._listener = None

    def _park(self, lane: str) -> None:
        """One wait per lane: a contention retry re-enters the hook, and a second wait
        would deadlock against a barrier nobody else is going to enter."""
        if "barrier.entered" in self.log.events(lane):
            return
        self.log.record(lane, "barrier.entered")
        self.barrier.wait(timeout=BARRIER_TIMEOUT)
        if self.gate is not None and not self.gate.wait(timeout=BARRIER_TIMEOUT):
            self.log.record(lane, "gate.timeout")


@pytest.fixture
def lane_hooks(monkeypatch):
    """Build and install one `LaneHooks`, and always take its listener off again."""
    built: list[LaneHooks] = []

    def make(
        log: CheckpointLog,
        barrier: threading.Barrier,
        position: str,
        *,
        gate: threading.Event | None = None,
    ) -> LaneHooks:
        hooks = LaneHooks(log, barrier, position, gate=gate)
        hooks.install(monkeypatch)
        built.append(hooks)
        return hooks

    try:
        yield make
    finally:
        for hooks in built:
            hooks.remove()


def _run_lane(log: CheckpointLog, results: dict, lane: str, call):
    """Drive one lane's request and record how it ended, exception included."""
    try:
        response = call()
        results[lane] = response
        log.record(lane, f"lane.finished({response.status_code})")
    except BaseException as exc:  # noqa: BLE001 - recorded, then asserted on
        results[lane] = exc
        log.record(lane, f"lane.finished({type(exc).__name__})")


def _join(threads, log: CheckpointLog, barrier: threading.Barrier) -> None:
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=JOIN_TIMEOUT)
            assert not thread.is_alive(), "a lane never finished"
    finally:
        # Cleanup, never a result: §12.2 is explicit that a broken barrier proves nothing.
        barrier.abort()


def _assert_lanes_clean(log: CheckpointLog, results: dict, lanes: tuple[str, ...]) -> dict:
    """§12.2's four failure conditions, checked before any arm-specific assertion."""
    finished = log.finished()
    assert set(finished) == set(lanes), finished
    for lane in lanes:
        assert not isinstance(results.get(lane), BaseException), results.get(lane)
        assert "BrokenBarrierError" not in finished[lane], finished
        assert "barrier.entered" in log.events(lane), log.events(lane)
    return finished


def _flushed(log: CheckpointLog, lane: str) -> set[str]:
    """Every model class this lane inserted, read off its `write.flushed(...)` events."""
    names: set[str] = set()
    for event_name in log.events(lane):
        if event_name.startswith("write.flushed("):
            names.update(event_name.partition("(")[2].rstrip(")").split(","))
    return names


def _version_five_document(client, settings, pid):
    """A document at **`version = 5`** with latest revision r3, exactly as §12.2 states.

    `create` lands at 1, two revision uploads make it 3, and an archive/unarchive pair
    makes it 5 without adding a fourth revision — so r3 really is the latest and really is
    undecided when the race starts.
    """
    created, _ = create_document(client, settings, pid, key="race5-create")
    document_id = created["document"]["id"]
    _second, _ = upload_revision(client, settings, pid, document_id, 1, key="race5-r2")
    third, _ = upload_revision(client, settings, pid, document_id, 2, key="race5-r3")
    archived = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document_id}/archive",
            headers=upload_headers(settings, "admin", content_type="application/json", if_match=3),
        ),
        200,
    )["data"]["document"]
    restored = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document_id}/unarchive",
            headers=upload_headers(
                settings, "admin", content_type="application/json", if_match=archived["version"]
            ),
        ),
        200,
    )["data"]["document"]
    assert restored["version"] == 5, restored["version"]
    assert restored["archived_at"] is None
    return document_id, third["revision"]["id"]


# --------------------------------------------------------------------------- #
# §12.2 arm 1 — approve and reject racing on r3 under one original `If-Match: "5"`
# --------------------------------------------------------------------------- #


def test_s12_2_1_approve_and_reject_racing_on_one_validator(race_env, lane_hooks):
    """The winner's CAS bumps 5 → 6 and answers 200; the loser's CAS matches 0 rows and
    answers **412 `VERSION_CONFLICT`**, not 409 — §10 puts a stale version ahead of every
    business refusal. Exactly **1** approval row.

    The two requests carry **distinct `Idempotency-Key` values**: a shared key would make
    the loser a replay of the winner and test nothing.
    """
    client, factory, settings, pid = race_env
    document_id, revision_id = _version_five_document(client, settings, pid)
    csrf = cookie_login(client, "admin")

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    lane_hooks(log, barrier, "pre_lock")
    results: dict[str, object] = {}

    def call(lane: str, decision: str):
        sent = {
            "If-Match": '"5"',
            "Idempotency-Key": f"race-{lane}",
            "X-CSRF-Token": csrf,
            LANE_HEADER: lane,
        }
        return client.post(
            f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision_id}/decision",
            json={"decision": decision, "note": "racing" if decision == "rejected" else ""},
            headers=sent,
        )

    threads = [
        threading.Thread(
            target=_run_lane,
            args=(log, results, lane, lambda lane=lane, d=d: call(lane, d)),
            daemon=True,
        )
        for lane, d in (("approve", "approved"), ("reject", "rejected"))
    ]
    _join(threads, log, barrier)
    finished = _assert_lanes_clean(log, results, ("approve", "reject"))

    statuses = sorted(int(value) for value in finished.values())
    assert statuses == [200, 412], finished
    winner = next(lane for lane in ("approve", "reject") if finished[lane] == "200")
    loser = next(lane for lane in ("approve", "reject") if lane != winner)
    envelope(results[loser], 412, code="VERSION_CONFLICT")
    assert results[winner].headers["ETag"] == '"6"'

    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)) == 1
        approval = db.scalars(select(DeliveryDocumentApproval)).one()
        assert approval.revision_id == revision_id
        assert approval.decision == ("approved" if winner == "approve" else "rejected")
        document = db.get(DeliveryDocument, document_id)
        assert document.version == 6, "the CAS bumped once, not twice"

    # **Commits, not checkpoint counts** (I9). Exactly one lane committed, it is the
    # winner, and on SQLite the loser did not even reach the locks until after that
    # commit — which is the engine's write lock serializing them, asserted from the log.
    assert log.order("write.committed") == [winner], log.entries
    assert log.order("barrier.entered") in (["approve", "reject"], ["reject", "approve"])
    if _dialect(factory) == "sqlite":
        # Against `write.commit_issued` rather than `write.committed`: the loser's no-op
        # `UPDATE users` unblocks the instant the winner's `COMMIT` lands on the engine,
        # so comparing two Python timestamps taken on either side of that same moment is
        # a scheduling race. `commit_issued` is before the `COMMIT` is sent, so a lane
        # that was still blocked then was genuinely serialized behind this one.
        assert _strictly_before(
            log, (winner, "write.commit_issued"), (loser, "write.locks_acquired")
        ), log.entries


def _dialect(factory) -> str:
    with factory() as db:
        return db.get_bind().dialect.name


def _strictly_before(log: CheckpointLog, first, second) -> bool:
    """Is `(lane, event)` recorded strictly before `(lane, event)`? Log order only."""
    entries = log.entries
    try:
        left = next(i for i, row in enumerate(entries) if (row[0], row[1]) == first)
        right = next(i for i, row in enumerate(entries) if (row[0], row[1]) == second)
    except StopIteration:
        return False
    return left < right


# --------------------------------------------------------------------------- #
# §12.2 arms 2-4 — the three refusals that are deliberately **not** races
# --------------------------------------------------------------------------- #


def test_s12_2_2_a_second_decision_with_a_refreshed_validator_is_already_decided(race_env):
    """Re-read the document (now `version = 6`), decide r3 again with `If-Match: "6"` →
    409 `REVISION_ALREADY_DECIDED`, still exactly 1 approval row."""
    client, factory, settings, pid = race_env
    document_id, revision_id = _version_five_document(client, settings, pid)
    csrf = cookie_login(client, "admin")
    first = _decide(client, pid, document_id, revision_id, version=5, csrf=csrf, key="arm2-a")
    envelope(first, 200)
    again = _decide(client, pid, document_id, revision_id, version=6, csrf=csrf, key="arm2-b")
    envelope(again, 409, code="REVISION_ALREADY_DECIDED")
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)) == 1


def test_s12_2_3_a_superseded_revision_is_not_latest(race_env):
    """Upload r4 (`version` → 7), then decide the superseded r3 with `If-Match: "7"` →
    409 `REVISION_NOT_LATEST`."""
    client, _factory, settings, pid = race_env
    document_id, revision_id = _version_five_document(client, settings, pid)
    csrf = cookie_login(client, "admin")
    envelope(_decide(client, pid, document_id, revision_id, version=5, csrf=csrf, key="arm3-a"), 200)
    upload_revision(client, settings, pid, document_id, 6, key="arm3-r4")
    refused = _decide(client, pid, document_id, revision_id, version=7, csrf=csrf, key="arm3-b")
    envelope(refused, 409, code="REVISION_NOT_LATEST")


def test_s12_2_4_a_replayed_key_with_a_different_body_is_key_reuse(race_env):
    """Same key, different decision → 409 `IDEMPOTENCY_KEY_REUSED`, no second row."""
    client, factory, settings, pid = race_env
    document_id, revision_id = _version_five_document(client, settings, pid)
    csrf = cookie_login(client, "admin")
    envelope(
        _decide(client, pid, document_id, revision_id, version=5, csrf=csrf, key="arm4"), 200
    )
    reused = _decide(
        client,
        pid,
        document_id,
        revision_id,
        version=6,
        csrf=csrf,
        key="arm4",
        decision="rejected",
        note="different body",
    )
    envelope(reused, 409, code="IDEMPOTENCY_KEY_REUSED")
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)) == 1


def _decide(
    client,
    pid,
    document_id,
    revision_id,
    *,
    version,
    csrf,
    key,
    decision="approved",
    note="",
):
    return client.post(
        f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision_id}/decision",
        json={"decision": decision, "note": note},
        headers={"If-Match": f'"{version}"', "Idempotency-Key": key, "X-CSRF-Token": csrf},
    )


# --------------------------------------------------------------------------- #
# §12.2 item 5 — authorization revoked mid-write, at both barrier positions
# --------------------------------------------------------------------------- #

#: The four revocations, each as the statement that applies it and the status the write
#: must answer once it re-resolves against the revoked state (`authorize_attempt`).
#: `logout` is the only 401: the credential itself is gone. The other three leave the
#: credential live and fail the account/area/authority checks, all of which are the
#: generic 404 (§1.2) — a revoked *authority* must not be distinguishable from a document
#: that was never there.
REVOCATIONS = {
    "logout": (("UPDATE auth_sessions SET revoked_at = :now WHERE user_id = :uid",), 401),
    "deactivate": (("UPDATE users SET active = :off WHERE id = :uid",), 404),
    "demote": (("UPDATE users SET role = 'viewer' WHERE id = :uid",), 404),
    "membership": (
        (
            # **The project lock first, exactly as every application path takes it.**
            # `lock_project` (`concurrency.py:379-404`) bumps `write_seq` on the
            # `delivery_projects` row, and that is what serializes membership writes —
            # a bare `DELETE FROM delivery_project_members` takes no lock at all, so on
            # PostgreSQL it would commit inside the window and this arm would be
            # measuring a path the API does not have rather than the claim in §12.2.
            "UPDATE delivery_projects SET write_seq = write_seq + 1 WHERE id = :pid",
            "DELETE FROM delivery_project_members WHERE project_id = :pid AND user_id = :uid",
        ),
        404,
    ),
}


@pytest.fixture
def revocation_env(file_env):
    """A project the `manager` account manages **by membership**, with one document.

    Membership rather than the global admin on purpose: `membership` is one of the four
    revocations, and an admin keeps its authority whatever the membership table says.
    """
    client, factory, settings = file_env
    project = make_project(client, settings, "admin", slug="revoke")
    pid = project["id"]
    with factory() as db:
        manager_id = user_id(db, "manager")
    add_member(client, settings, pid, manager_id, kind="manager", key="rv-member")
    created, _ = create_document(client, settings, pid, key="rv-doc")
    return client, factory, settings, pid, created["document"], manager_id


def _apply_revocation(factory, kind: str, *, pid: int, uid: int) -> None:
    statements, _status = REVOCATIONS[kind]
    with factory() as rival:
        for statement in statements:
            rival.execute(
                text(statement),
                {"now": utc_now(), "uid": uid, "pid": pid, "off": False},
            )
        rival.commit()


def _revision_upload(client, pid, document_id, *, version, key, lane, csrf=None, bearer=None):
    body, content_type = multipart(
        b"revoked-window revision", filename="rv.txt", media_type="text/plain"
    )
    sent = {
        "Content-Type": content_type,
        "If-Match": f'"{version}"',
        "Idempotency-Key": key,
        LANE_HEADER: lane,
    }
    if csrf is not None:
        sent["X-CSRF-Token"] = csrf
    if bearer is not None:
        sent.update(bearer)
    return client.put(
        f"{PREFIX}/{pid}/documents/{document_id}/revisions", content=body, headers=sent
    )


#: How long the revoking statement must *fail* to commit while the write holds the lock
#: before the arm accepts "it is blocked". Short on purpose: the pass is the timeout, so a
#: long one would only slow the suite down, and the claim it makes is one-sided — a
#: statement that commits inside this window definitely was not held back.
BLOCKED_PROBE_SECONDS = 0.6


def _blocking_revocation(
    factory, kind: str, *, pid: int, uid: int, log: CheckpointLog, issued, committed
) -> None:
    """Issue the revoking statements from a second connection and record both moments.

    Round 2 released the parked write *first* and only then issued this SQL, so "the
    revocation landed after the write" was equally consistent with the scheduler simply
    running it later — the review's I9 finding. It is now issued **while the write is
    parked and holding positions 1-3**, and the caller proves it is still uncommitted
    before releasing the write.

    On SQLite the first act has to be `BEGIN IMMEDIATE`, not the `UPDATE` itself: a
    deferred transaction takes SHARED to read before it asks for RESERVED, while a writer
    trying to `COMMIT` needs EXCLUSIVE — each then holds what the other wants and SQLite
    answers both with `SQLITE_BUSY` instead of queueing. `BEGIN IMMEDIATE` releases SHARED
    on a failed attempt and holds nothing while it retries, so this genuinely queues
    behind the write. On PostgreSQL the `UPDATE` blocks on the row lock directly and holds
    nothing the write needs, so no such care is required.
    """
    statements, _status = REVOCATIONS[kind]
    with factory() as rival:
        connection = rival.connection()  # The pool checkout, before the blocking act.
        dialect = rival.get_bind().dialect.name
        log.record("revoke", "revoke.sql_issued")
        issued.set()
        if dialect == "sqlite" and not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        for statement in statements:
            rival.execute(
                text(statement), {"now": utc_now(), "uid": uid, "pid": pid, "off": False}
            )
        rival.commit()
    log.record("revoke", "revoke.committed")
    committed.set()


def _write_effects(factory, document_id: int, key: str) -> dict:
    """Everything §12.2 says must be absent when a pre-lock revocation refuses a write."""
    with factory() as db:
        revisions = db.scalar(
            select(func.count())
            .select_from(DeliveryDocumentRevision)
            .where(DeliveryDocumentRevision.document_id == document_id)
        )
        contents = db.scalar(
            select(func.count()).select_from(DeliveryDocumentRevisionContent)
        )
        receipts = db.scalar(
            select(func.count())
            .select_from(IdempotencyRecord)
            .where(IdempotencyRecord.key == key)
        )
        audits = db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "delivery.document.revision_added")
        )
        version = db.get(DeliveryDocument, document_id).version
        return {
            "revisions": revisions,
            "contents": contents,
            "receipts": receipts,
            "audits": audits,
            "version": version,
        }


@pytest.mark.parametrize("kind", sorted(REVOCATIONS))
def test_s12_2_5a_a_pre_lock_revocation_refuses_and_commits_nothing(
    revocation_env, lane_hooks, kind
):
    """**(a) Pre-lock revocation — both engines, same expectation.**

    The write lane parks *before* `lock_users`: its authorization read has rolled back and
    position 1 is not yet taken, a point every engine reaches, so this arm never depends
    on an interleaving SQLite cannot give. The revoking statement commits, the lane is
    released, takes the locks and re-resolves against the revoked state → 401/403/404 per
    the recheck contract, with **nothing committed**.
    """
    client, factory, _settings, pid, document, manager_id = revocation_env
    document_id = document["id"]
    csrf = cookie_login(client, "manager")
    before = _write_effects(factory, document_id, f"rv-{kind}")

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    lane_hooks(log, barrier, "pre_lock", gate=gate)
    results: dict[str, object] = {}

    def revoke():
        # The barrier first, so the write lane is provably **parked** — a revocation
        # applied before it even started would be refused by the area dependency, which
        # is a different test. Then the revocation commits, and only the gate releases
        # the lane: the ordering §12.2(a) names is produced by construction, not hoped for.
        barrier.wait(timeout=BARRIER_TIMEOUT)
        _apply_revocation(factory, kind, pid=pid, uid=manager_id)
        log.record("revoke", "revoke.committed")
        gate.set()
        log.record("revoke", "lane.finished(0)")

    threads = [
        threading.Thread(
            target=_run_lane,
            args=(
                log,
                results,
                "write",
                lambda: _revision_upload(
                    client,
                    pid,
                    document_id,
                    version=document["version"],
                    key=f"rv-{kind}",
                    lane="write",
                    csrf=csrf,
                ),
            ),
            daemon=True,
        ),
        threading.Thread(target=revoke, daemon=True),
    ]
    _join(threads, log, barrier)

    finished = log.finished()
    assert set(finished) == {"write", "revoke"}, finished
    assert "BrokenBarrierError" not in finished["write"], finished
    assert not isinstance(results["write"], BaseException), results["write"]
    assert "gate.timeout" not in log.events("write"), log.entries

    expected = REVOCATIONS[kind][1]
    assert results["write"].status_code == expected, results["write"].text
    assert finished["write"] == str(expected), finished

    # The ordering §12.2(a) names, from the log and never from the clock.
    assert _strictly_before(log, ("revoke", "revoke.committed"), ("write", "write.locks_acquired")), (
        log.entries
    )
    assert log.order("write.committed") == [], log.entries
    assert _write_effects(factory, document_id, f"rv-{kind}") == before


@pytest.mark.parametrize("kind", sorted(REVOCATIONS))
def test_s12_2_5b_a_late_revocation_is_serialized_behind_the_write(
    revocation_env, lane_hooks, kind
):
    """**(b) Late revocation — parked after `perform`, before `lock_credential`.**

    On SQLite every one of the four — logout included — sits behind the engine write
    lock, so the revoking statement **waits until this write commits**: the write succeeds
    (one revision, one audit row, `version` bumped once), the revocation lands immediately
    after and the *next* request from that caller is refused. The log must show this
    write's commit **issued** before `revoke.committed`; a revocation that committed first
    would mean the lock does not hold what §12.2 claims, and this fails rather than
    adapting.

    The construction is what makes that an observation rather than a hope (I9). The
    revoking statement is issued from a second connection **while the write is parked**,
    and the arm then waits `BLOCKED_PROBE_SECONDS` for it to commit and requires that it
    does **not** before releasing the write — so "the revocation landed afterwards"
    cannot be the scheduler having simply run it later, which is what releasing the write
    first could never rule out.

    On PostgreSQL the logout arm is the one exception §12.2 spells out — `auth_sessions`
    is held by nothing in positions 1-3 — so the expectation is asserted **by dialect**
    and a silent SQLite fallback cannot pass as the PostgreSQL case.
    """
    client, factory, _settings, pid, document, manager_id = revocation_env
    document_id = document["id"]
    dialect = _dialect(factory)
    csrf = cookie_login(client, "manager")

    # PostgreSQL's logout is §12.2's one exception: `auth_sessions` is held by nothing in
    # positions 1-3, so that revocation **can** commit inside the window. Everything else,
    # and everything on SQLite, is held back until this write commits.
    serialized = dialect == "sqlite" or kind != "logout"

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    lane_hooks(log, barrier, "post_perform", gate=gate)
    results: dict[str, object] = {}

    # **Which side of the gate the revocation sits on is the engine's answer, not a
    # convenience.** Where the locks serialize it, the revoking statement is issued while
    # the write is still parked and *proved* to be stuck before the write is released —
    # that is the serialization §12.2 claims, and it is the half round 2 was missing
    # (releasing first made "it landed afterwards" indistinguishable from the scheduler
    # running it later). Where they do not (a logout on PostgreSQL writes only
    # `auth_sessions`, which positions 1-3 do not hold), the revocation is committed
    # *before* the gate opens, which is the only way to drive the window
    # `lock_credential` exists to close rather than racing for it.
    revoke_first = not serialized

    def revoke():
        barrier.wait(timeout=BARRIER_TIMEOUT)
        log.record("revoke", "revoke.attempted")
        if revoke_first:
            _apply_revocation(factory, kind, pid=pid, uid=manager_id)
            log.record("revoke", "revoke.committed")
            gate.set()
            log.record("revoke", "lane.finished(0)")
            return
        issued = threading.Event()
        committed = threading.Event()
        applier = threading.Thread(
            target=_blocking_revocation,
            args=(factory, kind),
            kwargs={
                "pid": pid,
                "uid": manager_id,
                "log": log,
                "issued": issued,
                "committed": committed,
            },
            daemon=True,
        )
        applier.start()
        if not issued.wait(timeout=BARRIER_TIMEOUT):
            log.record("revoke", "revoke.never_issued")
        # **The probe, and the whole point of the arm.** The revoking statement is in
        # flight and the write is still parked holding positions 1-3. A `committed` that
        # fires inside this window means the lock does not hold what §12.2 claims, so the
        # timeout is the pass and the event is the failure — recorded either way, then
        # asserted, so a different valid outcome fails loudly instead of hanging.
        blocked = not committed.wait(timeout=BLOCKED_PROBE_SECONDS)
        log.record("revoke", f"revoke.blocked({blocked})")
        gate.set()
        applier.join(timeout=JOIN_TIMEOUT)
        if applier.is_alive():
            log.record("revoke", "revoke.applier_alive")
        log.record("revoke", "lane.finished(0)")

    threads = [
        threading.Thread(
            target=_run_lane,
            args=(
                log,
                results,
                "write",
                lambda: _revision_upload(
                    client,
                    pid,
                    document_id,
                    version=document["version"],
                    key=f"late-{kind}",
                    lane="write",
                    csrf=csrf,
                ),
            ),
            daemon=True,
        ),
        threading.Thread(target=revoke, daemon=True),
    ]
    _join(threads, log, barrier)

    finished = log.finished()
    assert set(finished) == {"write", "revoke"}, finished
    assert "BrokenBarrierError" not in finished["write"], finished
    assert not isinstance(results["write"], BaseException), results["write"]
    assert "gate.timeout" not in log.events("write"), log.entries
    assert "revoke.committed" in log.events("revoke"), log.entries

    if serialized:
        assert results["write"].status_code == 200, results["write"].text
        # **The ordering has to be a database fact, not a thread-scheduling race.**
        # `write.committed` and `revoke.committed` are both recorded by Python *after*
        # their `COMMIT`s return, and the blocked revoking statement unblocks the instant
        # this write's `COMMIT` lands on the server — so their relative timestamps are a
        # coin toss under load, and asserting on them made this arm flaky on PostgreSQL.
        # What the lock actually guarantees is that the revocation could not commit
        # **inside the window**, so the fixed point is `write.commit_issued`
        # (SQLAlchemy's `before_commit`, fired before the `COMMIT` is sent): a statement
        # that was still blocked then cannot have committed before it.
        assert "write.committed" in log.events("write"), log.entries
        # The revoking SQL really was in flight while this write held the lock...
        assert "revoke.never_issued" not in log.events("revoke"), log.entries
        assert "revoke.applier_alive" not in log.events("revoke"), log.entries
        assert "revoke.blocked(True)" in log.events("revoke"), log.entries
        assert _strictly_before(
            log, ("revoke", "revoke.sql_issued"), ("write", "write.commit_issued")
        ), log.entries
        # ...and only landed once the write's own `COMMIT` was on its way.
        assert _strictly_before(
            log, ("write", "write.commit_issued"), ("revoke", "revoke.committed")
        ), log.entries
        with factory() as db:
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(DeliveryDocumentRevision)
                    .where(DeliveryDocumentRevision.document_id == document_id)
                )
                == 2
            )
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.action == "delivery.document.revision_added")
                )
                == 1
            )
            assert db.get(DeliveryDocument, document_id).version == document["version"] + 1
        # And the **next** request from that caller is refused.
        follow_up = _revision_upload(
            client,
            pid,
            document_id,
            version=document["version"] + 1,
            key=f"late-{kind}-next",
            lane="after",
            csrf=csrf,
        )
        # 401/403/404 — the exact one depends on which gate catches it first: a
        # deactivated account is the auth dependency's own 403 ("Account is disabled"),
        # a demoted or unmembered one is the generic 404, a revoked session a 401. §12.2
        # names the set, not one code, and none of the three leaks whether the document
        # exists.
        assert follow_up.status_code in (401, 403, 404), follow_up.text
    else:  # pragma: no cover - PostgreSQL only
        # `take_credential_lock`'s conditional no-op `UPDATE` matches 0 rows.
        assert results["write"].status_code == 401, results["write"].text
        assert log.order("write.committed") == [], log.entries
        with factory() as db:
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(DeliveryDocumentRevision)
                    .where(DeliveryDocumentRevision.document_id == document_id)
                )
                == 1
            )
            assert db.get(DeliveryDocument, document_id).version == document["version"]


def test_s12_2_5b_a_bearer_lane_has_no_session_row_and_needs_none(
    revocation_env, lane_hooks
):
    """§12.2's last bullet: a bearer credential has no `auth_sessions` row to lock, so a
    logout cannot touch it and its expectation is the serialized one on **both** engines.
    """
    client, factory, settings, pid, document, manager_id = revocation_env
    document_id = document["id"]

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    lane_hooks(log, barrier, "post_perform", gate=gate)
    results: dict[str, object] = {}

    def revoke():
        barrier.wait(timeout=BARRIER_TIMEOUT)
        log.record("revoke", "revoke.attempted")
        gate.set()
        _apply_revocation(factory, "logout", pid=pid, uid=manager_id)
        log.record("revoke", "revoke.committed")
        log.record("revoke", "lane.finished(0)")

    threads = [
        threading.Thread(
            target=_run_lane,
            args=(
                log,
                results,
                "write",
                lambda: _revision_upload(
                    client,
                    pid,
                    document_id,
                    version=document["version"],
                    key="bearer-late",
                    lane="write",
                    bearer=headers(settings, "manager"),
                ),
            ),
            daemon=True,
        ),
        threading.Thread(target=revoke, daemon=True),
    ]
    _join(threads, log, barrier)

    finished = log.finished()
    assert set(finished) == {"write", "revoke"}, finished
    assert "BrokenBarrierError" not in finished["write"], finished
    assert results["write"].status_code == 200, results["write"].text
    assert log.order("write.committed") == ["write"], log.entries
