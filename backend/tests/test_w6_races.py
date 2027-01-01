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

**Contention is observed from the engine, and the observation is falsifiable.** A
checkpoint saying "the competing statement was issued" plus "it had not committed yet"
is necessary and *not sufficient*: a lane that never dispatched its SQL produces exactly
the same two records, which is the round-3 review's Important #1. So every arm that
claims one transaction was *blocked by* another now asks the engine:

- **PostgreSQL 17** — the blocked backend names itself with
  `set_config('application_name', …, true)` (unique per test), and a *third* connection
  polls `pg_stat_activity`, under a bounded timeout, until that backend shows
  `wait_event_type = 'Lock'` **and** `pg_blocking_pids(pid)` contains the holder's
  `pg_backend_pid()`. Only then is the holder released, so the wait is a fact the server
  reported while the holder still held the lock.
- **SQLite** — there are no per-row locks and no `pg_stat_activity`, so the engine's
  answer is `SQLITE_BUSY`: a *second* `sqlite3` connection on the same file attempts
  `BEGIN IMMEDIATE` with `timeout=0` while the lane is parked, and the driver's own
  result code — not the exception class, and not its message — is what says another
  transaction holds RESERVED. Any other `OperationalError` is re-raised. Deferred would
  be the wrong probe: it takes SHARED first and deadlocks against a committing writer
  instead of reporting busy.

Each race carries a **negative control** (`..._negative_control`) that removes the
serialization with a *test-only* switch — `LaneHooks(remove_locks=True)` replaces
`lock_users`/`lock_project` with no-ops for the hooked lanes, or the lane is parked
before it takes any write lock where an engine-wide lock cannot be removed at all — and
asserts the probe **fails** to observe contention. Production code is untouched: the
switch lives in this module. A proof that cannot fail is not a proof.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import OperationalError as SAOperationalError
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
        #: A `Condition`, not a bare `Lock`, so `await_event` can block on a checkpoint
        #: instead of sleeping until one is probably there.
        self._cond = threading.Condition()
        self.entries: list[tuple[str, str, int]] = []

    def record(self, lane: str, event: str) -> None:
        with self._cond:
            self.entries.append((lane, event, time.monotonic_ns()))
            self._cond.notify_all()

    def events(self, lane: str) -> list[str]:
        with self._cond:
            return [event for name, event, _ in self.entries if name == lane]

    def order(self, event: str) -> list[str]:
        with self._cond:
            return [name for name, candidate, _ in self.entries if candidate == event]

    def finished(self) -> dict[str, str]:
        with self._cond:
            return {
                name: event.partition("(")[2].rstrip(")")
                for name, event, _ in self.entries
                if event.startswith("lane.finished")
            }

    def await_event(self, lane: str, event: str, *, timeout: float, prefix: bool = False) -> bool:
        """Block until `(lane, event)` is recorded; return whether it arrived.

        Bounded, and the timeout is *returned* rather than slept through — the caller
        records it as evidence and asserts on it, so a lane that never reached the
        checkpoint fails loudly instead of being waited out. `prefix=True` matches
        `lane.finished(...)`, whose status is part of the event name.
        """

        def present() -> bool:
            return any(
                name == lane and (found.startswith(event) if prefix else found == event)
                for name, found, _ in self.entries
            )

        deadline = time.monotonic() + timeout
        with self._cond:
            while not present():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True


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
    #: engine reaches); `post_lock` is after `lock_project` (position 2, so the lane holds
    #: the project row and has run nothing of `perform`); `post_perform` is inside
    #: `lock_credential` (position 4, after `perform` and while positions 1-3 are held).
    POSITIONS = ("pre_lock", "post_lock", "post_perform")

    def __init__(
        self,
        log: CheckpointLog,
        barrier: threading.Barrier,
        position: str,
        *,
        gate: threading.Event | None = None,
        gate_timeout: float = BARRIER_TIMEOUT,
        park_lanes: tuple[str, ...] | None = None,
        remove_locks: bool = False,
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
        #: How long the park waits on that gate before recording `gate.timeout` and
        #: running on. Bounded, and every arm treats the timeout as a **failure**; it is
        #: a parameter only so a meta-test can shorten it and prove those checks fire.
        self.gate_timeout = gate_timeout
        #: Which lanes park at `position`. `None` parks every hooked lane (the symmetric
        #: races); a holder/waiter race parks only the holder, so the waiter is free to
        #: run into the holder's lock and be *seen* waiting on it.
        self.park_lanes = park_lanes
        #: **Test-only** falsifying switch (§12.2 negative controls): skip the runner's
        #: `lock_users`/`lock_project` statements for hooked lanes, so the serialization
        #: this file claims to prove is genuinely absent and the probe must fail to
        #: observe it. Nothing in `backend/app` changes — this is a monkeypatch in the
        #: test process, and lanes without the test header are never affected.
        self.remove_locks = remove_locks
        #: Unique per test: a stale `application_name` from an earlier test (or another
        #: worker's cluster) must never be mistaken for this test's backend.
        self.tag = uuid4().hex[:12]
        self.lanes: dict[int, str] = {}
        #: Per lane, filled in on PostgreSQL by `_identify`.
        self.app_names: dict[str, str] = {}
        self.pids: dict[str, int] = {}

    def lane(self) -> str | None:
        return self.lanes.get(threading.get_ident())

    def app_name(self, lane: str) -> str:
        """The `application_name` this lane's backend answers to in `pg_stat_activity`."""
        return f"w6-race-{lane}-{self.tag}"

    #: Set by `install` so the fixture can take the global `Session` listeners off
    #: again: a leaked listener would record checkpoints for every later test.
    _listener = None

    def install(self, monkeypatch) -> None:
        real_run_write = documents_routes.run_write
        real_lock_users = concurrency.lock_users
        real_lock_project = concurrency.lock_project
        real_lock_credential = concurrency.lock_credential

        def hooked_run_write(**kwargs):
            lane = kwargs["request"].headers.get(LANE_HEADER)
            if lane is not None:
                self.lanes[threading.get_ident()] = lane
            return real_run_write(**kwargs)

        def hooked_lock_users(db, user_ids, *, mode="share"):
            lane = self.lane()
            if lane is not None:
                self._identify(db, lane)
                self.log.record(lane, "auth.read_rolled_back")
                if self.position == "pre_lock":
                    self._park(lane)
            if lane is not None and self.remove_locks:
                self.log.record(lane, "write.locks_removed")
            else:
                real_lock_users(db, user_ids, mode=mode)
            if lane is not None:
                self.log.record(lane, "write.locks_acquired")

        def hooked_lock_project(db, project_id, *, missing_ok=False):
            lane = self.lane()
            if lane is not None and self.remove_locks:
                # The project row is never touched, so two writes in the project are no
                # longer serialized by it. `True` is what a successful real lock returns;
                # every control runs against a project that exists.
                self.log.record(lane, "write.project_lock_removed")
                locked = True
            else:
                locked = real_lock_project(db, project_id, missing_ok=missing_ok)
            if lane is not None:
                self.log.record(lane, "write.project_locked")
                if self.position == "post_lock":
                    self._park(lane)
            return locked

        def hooked_lock_credential(db, credential):
            lane = self.lane()
            if lane is not None:
                self.log.record(lane, "write.perform_done")
                if self.position == "post_perform":
                    self._park(lane)
            return real_lock_credential(db, credential)

        monkeypatch.setattr(documents_routes, "run_write", hooked_run_write)
        monkeypatch.setattr(concurrency, "lock_users", hooked_lock_users)
        monkeypatch.setattr(concurrency, "lock_project", hooked_lock_project)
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

    def _identify(self, db, lane: str) -> None:
        """Name this lane's backend and record its pid, so a **third** connection can find
        it in `pg_stat_activity` and cross-check `pg_blocking_pids`.

        `SET` takes no bind parameters, so the name goes through
        `set_config(name, value, is_local)` with `is_local = true`: the name then belongs
        to *this* transaction and cannot ride a pooled connection into a later test.

        PostgreSQL only. SQLite has no such catalogue, and a statement here would also
        stop `lock_users`' no-op `UPDATE` from being the write transaction's **first**
        statement, which is the whole of position 1 on that engine.
        """
        if db.get_bind().dialect.name != "postgresql":
            return
        name = self.app_name(lane)
        db.execute(text("SELECT set_config('application_name', :name, true)"), {"name": name})
        self.app_names[lane] = name
        # `setdefault`: a contention retry re-enters this hook on the same connection, so
        # the pid is unchanged, but the transaction-local name has to be re-applied.
        self.pids.setdefault(lane, int(db.scalar(text("SELECT pg_backend_pid()"))))

    def _park(self, lane: str) -> None:
        """One wait per lane: a contention retry re-enters the hook, and a second wait
        would deadlock against a barrier nobody else is going to enter."""
        if self.park_lanes is not None and lane not in self.park_lanes:
            return
        if "barrier.entered" in self.log.events(lane):
            return
        self.log.record(lane, "barrier.entered")
        self.barrier.wait(timeout=BARRIER_TIMEOUT)
        if self.gate is not None and not self.gate.wait(timeout=self.gate_timeout):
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
        gate_timeout: float = BARRIER_TIMEOUT,
        park_lanes: tuple[str, ...] | None = None,
        remove_locks: bool = False,
    ) -> LaneHooks:
        hooks = LaneHooks(
            log,
            barrier,
            position,
            gate=gate,
            gate_timeout=gate_timeout,
            park_lanes=park_lanes,
            remove_locks=remove_locks,
        )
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


def _assert_lanes_clean(
    log: CheckpointLog,
    results: dict,
    lanes: tuple[str, ...],
    *,
    parked: tuple[str, ...] | None = None,
) -> dict:
    """§12.2's four failure conditions, checked before any arm-specific assertion.

    `parked` names the lanes that were supposed to meet the barrier; in a holder/waiter
    race only the holder does, because the waiter's job is to run into the holder's lock.
    """
    parked = lanes if parked is None else parked
    finished = log.finished()
    assert set(finished) == set(lanes), finished
    for lane in lanes:
        assert not isinstance(results.get(lane), BaseException), results.get(lane)
        assert "BrokenBarrierError" not in finished[lane], finished
        if lane in parked:
            assert "barrier.entered" in log.events(lane), log.events(lane)
    return finished


# --------------------------------------------------------------------------- #
# Engine-observed contention: ask the server, do not infer it from checkpoints
# --------------------------------------------------------------------------- #

#: How long the `pg_stat_activity` poll waits for the blocked backend to show up.
LOCK_WAIT_TIMEOUT = 5.0
#: The same poll in a negative control, where the point is that it finds nothing. Shorter
#: on purpose — the control also asserts the competing statement *committed* inside the
#: window, which is the independent half of "it was never blocked".
CONTROL_LOCK_WAIT_TIMEOUT = 2.0
#: Poll interval. Not a synchronization sleep: `pg_stat_activity` publishes no event to
#: wait on, so the only way to read it is to read it again. Every *decision* this file
#: makes is still taken from the row the server returned, never from elapsed time.
LOCK_WAIT_POLL_INTERVAL = 0.02

_ACTIVITY = text(
    "SELECT pid, state, wait_event_type, wait_event, pg_blocking_pids(pid) AS blockers, "
    "left(query, 120) AS query "
    "FROM pg_stat_activity WHERE application_name = :name"
)


def _engine(factory):
    with factory() as db:
        return db.get_bind()


def _await_lock_wait(
    factory,
    *,
    application_name: str,
    holder_pid: int | None,
    timeout: float = LOCK_WAIT_TIMEOUT,
) -> tuple[dict | None, list[dict]]:
    """Poll `pg_stat_activity` until `application_name`'s backend waits on a **lock** held
    by `holder_pid`. Returns `(observed row | None, the samples taken)`.

    A *third* connection: the holder is parked and the waiter is blocked, so neither of
    them can answer this. The two predicates are both required — `wait_event_type` alone
    says "waiting on some lock", and `pg_blocking_pids` is what ties the wait to *this*
    test's holder rather than to anything else on the cluster.

    Each poll ends its own transaction. `pg_stat_activity` is snapshotted per transaction
    (`stats_fetch_consistency`), so re-running the query inside one transaction would
    return the first reading forever and the poll could never see the wait begin.
    """
    if holder_pid is None:
        return None, []
    deadline = time.monotonic() + timeout
    samples: list[dict] = []
    with _engine(factory).connect() as probe:
        while True:
            rows = probe.execute(_ACTIVITY, {"name": application_name}).mappings().all()
            probe.rollback()  # New transaction per poll; see the docstring.
            for row in rows:
                sample = dict(row)
                samples.append(sample)
                if sample["wait_event_type"] == "Lock" and holder_pid in (
                    sample["blockers"] or []
                ):
                    return sample, samples
            if time.monotonic() >= deadline:
                return None, samples
            time.sleep(LOCK_WAIT_POLL_INTERVAL)


#: SQLite's two contention result codes. `SQLITE_BUSY` is "another connection holds the
#: lock"; `SQLITE_LOCKED` is the same answer for a conflict inside the same connection or
#: on a shared cache. Extended codes carry these in their low byte (`SQLITE_BUSY_SNAPSHOT`
#: is `5 | (2 << 8)`), so the comparison is against `code & 0xFF`.
SQLITE_BUSY = 5
SQLITE_LOCKED = 6


def _sqlite_lock_error(exc: BaseException) -> str | None:
    """The engine's **result code** for `exc`, or `None` if it is not lock contention.

    `sqlite3.OperationalError` is not a lock signal: the driver raises the same class for
    "disk I/O error", "no such table" and "attempt to write a readonly database", and a
    probe that read every one of them as `SQLITE_BUSY` would report contention whenever
    the database was simply broken — the round-6 review's Minor #1. Python 3.11+ exposes
    the driver's own answer as `sqlite_errorcode`/`sqlite_errorname`, so the code is read
    rather than the message guessed at, and an exception carrying no code at all (a
    hand-constructed one, or anything SQLAlchemy raised itself) is **not** evidence.

    `.orig` is unwrapped so a `sqlalchemy.exc.OperationalError` answers from the driver
    exception it wraps.
    """
    for candidate in (exc, getattr(exc, "orig", None)):
        if candidate is None:
            continue
        code = getattr(candidate, "sqlite_errorcode", None)
        if isinstance(code, int) and code & 0xFF in (SQLITE_BUSY, SQLITE_LOCKED):
            name = getattr(candidate, "sqlite_errorname", None)
            return str(name or code)
    return None


def _sqlite_write_lock_probe(factory) -> str:
    """Can a **second** connection take SQLite's write lock right now? The engine answers.

    `BEGIN IMMEDIATE` with `timeout=0` asks for RESERVED and refuses to busy-wait, so
    `SQLITE_BUSY` ("database is locked") is the engine stating that another transaction
    already holds it. A *deferred* `BEGIN` would be the wrong probe: it takes SHARED
    first and then deadlocks against a writer that needs EXCLUSIVE to commit, which
    reports busy for a reason that has nothing to do with the lane under test.

    Only a genuine `SQLITE_BUSY`/`SQLITE_LOCKED` is reported as contention. Any other
    `OperationalError` is **re-raised**: it is a broken database, not a held lock, and
    swallowing it here would turn a failure into this file's central piece of evidence.
    """
    path = _engine(factory).url.database
    assert path, "file_env must be file-backed for a second connection to contend"
    connection = sqlite3.connect(path, timeout=0)
    try:
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        name = _sqlite_lock_error(exc)
        if name is None:
            raise
        return f"sqlite_busy({name}: {exc})"
    else:
        connection.rollback()
        return "acquired"
    finally:
        connection.close()


def _assert_contention_observed(evidence: dict) -> None:
    """The engine reported the wait **while the holder was still parked**."""
    if evidence["dialect"] == "postgresql":
        observed = evidence.get("pg_lock_wait")
        assert observed is not None, evidence
        assert observed["wait_event_type"] == "Lock", evidence
        assert evidence["holder_pid"] in (observed["blockers"] or []), evidence
    else:
        assert str(evidence.get("sqlite_probe", "")).startswith("sqlite_busy"), evidence


def _assert_contention_not_observed(evidence: dict) -> None:
    """The falsifying half: with the serialization removed, the probe finds nothing."""
    if evidence["dialect"] == "postgresql":
        assert evidence.get("pg_lock_wait") is None, evidence
    else:
        assert evidence.get("sqlite_probe") == "acquired", evidence


class _RaisingConnection:
    """A `sqlite3` connection stand-in whose `BEGIN IMMEDIATE` raises `error`."""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.closed = False

    def execute(self, _sql):
        raise self._error

    def rollback(self):
        raise AssertionError("the probe never acquired anything, so it cannot roll back")

    def close(self):
        self.closed = True


def _sqlite_probe_factory(path):
    """The smallest `factory` `_sqlite_write_lock_probe` accepts: it only reads the bind."""
    engine = create_engine(f"sqlite:///{path}")

    class _Db:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def get_bind(self):
            return engine

    return _Db


def test_only_a_genuine_busy_result_code_is_sqlite_lock_evidence(tmp_path, monkeypatch):
    """r6 Minor #1: `OperationalError` alone is not the engine reporting contention.

    Three claims, in one place because they are the same claim:

    1. A real second connection locked out by `BEGIN IMMEDIATE` still reads as
       contention, and the verdict now carries the driver's own `SQLITE_BUSY`.
    2. The probe can come back `acquired`, so (1) is falsifiable rather than constant.
    3. An injected `OperationalError("disk I/O error")` — the review's reproduction — is
       **re-raised**, not returned: a broken database must fail the test rather than
       become its evidence. The pre-fix string for that very exception is shown passing
       `_assert_contention_observed`, which is what the re-raise prevents.

    A `sqlalchemy.exc.OperationalError` wrapping a driver busy error is also recognised
    through `.orig`, since that is how the same code arrives from a SQLAlchemy session.
    """
    path = tmp_path / "probe.db"
    holder = sqlite3.connect(path)
    driver_busy: sqlite3.OperationalError | None = None
    try:
        holder.execute("CREATE TABLE t (x INTEGER)")
        holder.commit()
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("INSERT INTO t VALUES (1)")
        verdict = _sqlite_write_lock_probe(_sqlite_probe_factory(path))
        rival = sqlite3.connect(path, timeout=0)
        try:
            rival.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            driver_busy = exc
        finally:
            rival.close()
    finally:
        holder.rollback()
        holder.close()

    # (3) comes first: it is the review's own reproduction, so the pre-fix probe must
    # fail *here* rather than on the wording of (1). A hand-constructed error carries no
    # result code at all, which is exactly the "not the engine's answer" case.
    injected = sqlite3.OperationalError("disk I/O error")
    assert getattr(injected, "sqlite_errorcode", None) is None
    assert _sqlite_lock_error(injected) is None
    opened: list[_RaisingConnection] = []

    def fake_connect(*_args, **_kwargs):
        opened.append(_RaisingConnection(injected))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", fake_connect)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        _sqlite_write_lock_probe(_sqlite_probe_factory(path))
    assert len(opened) == 1 and opened[0].closed, "the probe still closes its connection"
    monkeypatch.undo()  # The remaining halves use the real driver again.

    # Non-vacuity: the pre-fix probe returned this string for that exception, and the
    # contention assertion accepts it — so the refusal has to happen in the probe.
    _assert_contention_observed({"dialect": "sqlite", "sqlite_probe": f"sqlite_busy({injected})"})

    # (1) The genuine path, naming the engine's result code rather than its prose.
    assert verdict.startswith("sqlite_busy(SQLITE_BUSY"), verdict
    _assert_contention_observed({"dialect": "sqlite", "sqlite_probe": verdict})
    assert driver_busy is not None, "the second connection was never locked out"
    assert _sqlite_lock_error(driver_busy) == "SQLITE_BUSY"
    # ...including when SQLAlchemy wraps it.
    assert (
        _sqlite_lock_error(SAOperationalError("BEGIN IMMEDIATE", None, driver_busy))
        == "SQLITE_BUSY"
    )

    # (2) With the holder's transaction gone the same probe acquires.
    assert _sqlite_write_lock_probe(_sqlite_probe_factory(path)) == "acquired"


#: Checkpoints that prove a parked lane has moved on. `write.commit_issued` is recorded
#: before the `COMMIT` is sent and `write.committed` after it, so either one means the
#: holder was no longer merely holding its locks.
_HOLDER_RELEASED_EVENTS = ("write.commit_issued", "write.committed")


def _sample_holder_park(log: CheckpointLog, holder: str, *, waiter_finished: bool) -> dict:
    """The three facts behind "the waiter finished while the holder was still parked".

    **Called at the instant the waiter's completion is observed and before anything
    releases the holder**, because "while held" is a claim about that instant, and shared
    by every negative control so the rule cannot be implemented twice and drift — which is
    exactly what the r7 review found had happened (Minor #1: the revocation controls grew
    their own ordering check and it accepted a holder whose gate had expired).

    The "waiter" is whatever ran alongside the park: a second request lane in the
    holder/waiter races, or the revoking transaction of the §12.2 item 5 controls. Each
    fact is a separate key so `_assert_waiter_finished_while_held` fails by name.
    """
    holder_events = log.events(holder)
    left_park = [
        name
        for name in holder_events
        if name in _HOLDER_RELEASED_EVENTS or name.startswith("lane.finished")
    ]
    gate_timed_out = "gate.timeout" in holder_events
    return {
        "waiter_finished": waiter_finished,
        "holder_gate_timed_out": gate_timed_out,
        "holder_left_park_by": left_park,
        "holder_parked_at_waiter_finish": not left_park,
        "waiter_finished_while_held": bool(
            waiter_finished and not gate_timed_out and not left_park
        ),
    }


def _assert_waiter_finished_while_held(evidence: dict, log: CheckpointLog) -> None:
    """The waiter ran to completion **while the holder was still parked**.

    The negative controls' whole claim is that nothing held the waiter back, and that is
    only true if the holder was still sitting on its locks when the waiter finished. So
    each half is asserted on its own:

    - the holder's gate did **not** time out (a timeout is a failure, never evidence —
      a holder that ran on could have committed before the waiter even started);
    - the waiter's `lane.finished` arrived inside the bounded wait;
    - the holder had issued no `COMMIT` and had not finished at that sampled instant.
    """
    assert evidence.get("holder_gate_timed_out") is False, (
        "the holder's gate timed out: it was not parked when the waiter finished",
        evidence,
        log.entries,
    )
    assert evidence.get("waiter_finished") is True, (evidence, log.entries)
    assert evidence.get("holder_parked_at_waiter_finish") is True, (evidence, log.entries)
    assert evidence.get("waiter_finished_while_held") is True, (evidence, log.entries)


def _run_observed_race(
    *,
    factory,
    hooks: LaneHooks,
    log: CheckpointLog,
    barrier: threading.Barrier,
    gate: threading.Event,
    holder: str,
    waiter: str,
    holder_call,
    waiter_call,
    lock_wait_timeout: float = LOCK_WAIT_TIMEOUT,
    wait_for_waiter_finish: bool = False,
) -> tuple[dict, dict]:
    """Two concurrent writers, with the engine asked whether the second really waited.

    1. The holder starts and parks at `hooks.position`, holding whatever the runner has
       taken by then. This thread is the barrier's **second party**, so the park is a
       handshake rather than a guess.
    2. **On SQLite the probe is taken here, before the waiter exists** — that engine has
       one write lock, so a probe taken while the waiter is also writing could not say
       whose transaction it hit.
    3. The waiter starts and is allowed to reach its first locking statement
       (`auth.read_rolled_back` is recorded by the hook *before* the real lock, so this
       wait cannot be satisfied by the lock having already been taken).
    4. **On PostgreSQL the probe is the `pg_stat_activity` poll**, cross-checked against
       the holder's `pg_backend_pid()`.
    5. Only then is the holder released.

    `wait_for_waiter_finish` is for the **controls**: with the serialization removed the
    waiter is expected to run straight through, so the holder is kept parked until it has
    finished. That makes the control's outcome deterministic (the waiter wins, the holder
    answers 412 off its own CAS) instead of two unserialized lanes racing for real.

    Returns `(results, evidence)` and asserts nothing about either, so the same driver
    serves a proof and its falsifying control.
    """
    dialect = _dialect(factory)
    results: dict[str, object] = {}
    evidence: dict[str, object] = {"dialect": dialect}
    started: list[threading.Thread] = []
    holder_thread = threading.Thread(
        target=_run_lane, args=(log, results, holder, holder_call), daemon=True
    )
    waiter_thread = threading.Thread(
        target=_run_lane, args=(log, results, waiter, waiter_call), daemon=True
    )
    try:
        holder_thread.start()
        started.append(holder_thread)
        try:
            barrier.wait(timeout=BARRIER_TIMEOUT)
        except threading.BrokenBarrierError:
            evidence["barrier"] = "broken"
        if dialect == "sqlite":
            evidence["sqlite_probe"] = _sqlite_write_lock_probe(factory)
        waiter_thread.start()
        started.append(waiter_thread)
        evidence["waiter_reached_locks"] = log.await_event(
            waiter, "auth.read_rolled_back", timeout=BARRIER_TIMEOUT
        )
        if dialect == "postgresql":
            evidence["holder_pid"] = hooks.pids.get(holder)
            observed, samples = _await_lock_wait(
                factory,
                application_name=hooks.app_name(waiter),
                holder_pid=hooks.pids.get(holder),
                timeout=lock_wait_timeout,
            )
            evidence["pg_lock_wait"] = observed
            evidence["pg_samples"] = samples[-4:]
        if wait_for_waiter_finish:
            finished_in_time = log.await_event(
                waiter, "lane.finished", timeout=JOIN_TIMEOUT, prefix=True
            )
            # Sampled the moment the waiter's finish is seen and **before** the `finally`
            # releases anything, because "while held" is a claim about this instant. A
            # holder whose gate timed out is no longer parked: it ran on, took its locks
            # and may well have committed first, so the waiter's completion then says
            # nothing at all — the r6 review reproduced exactly that by shortening the
            # gate. Both conditions are recorded separately so each fails by name.
            evidence.update(_sample_holder_park(log, holder, waiter_finished=finished_in_time))
    finally:
        # Recorded for **every** arm, proof and control alike, and sampled here because
        # the `gate.set()` below is what ends the park: an arm whose holder ran on was not
        # parked while its probe was taken, whatever the probe came back with. The
        # `setdefault` leaves the waiter-finish sample above untouched where it was taken.
        evidence.setdefault("holder_gate_timed_out", "gate.timeout" in log.events(holder))
        # Cleanup, never a result: releasing the holder is what lets a failing arm end.
        gate.set()
        barrier.abort()
    for thread in started:
        thread.join(timeout=JOIN_TIMEOUT)
        assert not thread.is_alive(), "a lane never finished"
    return results, evidence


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
    factory,
    kind: str,
    *,
    pid: int,
    uid: int,
    log: CheckpointLog,
    issued,
    committed,
    app_name: str,
) -> None:
    """Issue the revoking statements from a second connection and record both moments.

    Round 2 released the parked write *first* and only then issued this SQL, so "the
    revocation landed after the write" was equally consistent with the scheduler simply
    running it later — the review's I9 finding. It is now issued **while the write is
    parked and holding positions 1-3**, and the caller proves from the engine that it is
    stuck there before releasing the write.

    **`revoke.sql_issued` is recorded where the statement is actually dispatched**, which
    round 3 found it was not: it used to fire before the `BEGIN IMMEDIATE`/`UPDATE` on
    every engine, so a lane that delayed its dispatch produced an identical log. On
    PostgreSQL this backend first names itself (`set_config`, which touches no row the
    write holds and therefore cannot block) and the event is recorded immediately before
    the first blocking statement, so the caller's `pg_stat_activity` poll is looking at a
    statement that is provably in flight.

    On SQLite the first act has to be `BEGIN IMMEDIATE`, not the `UPDATE` itself: a
    deferred transaction takes SHARED to read before it asks for RESERVED, while a writer
    trying to `COMMIT` needs EXCLUSIVE — each then holds what the other wants and SQLite
    answers both with `SQLITE_BUSY` instead of queueing. `BEGIN IMMEDIATE` releases SHARED
    on a failed attempt and holds nothing while it retries, so this genuinely queues
    behind the write. That statement *is* the blocking one, so `issued` is necessarily set
    before it — which is exactly why SQLite's contention evidence is the caller's
    independent `BEGIN IMMEDIATE` probe (`_sqlite_write_lock_probe`) and never this event.
    """
    statements, _status = REVOCATIONS[kind]
    with factory() as rival:
        connection = rival.connection()  # The pool checkout, before the blocking act.
        dialect = rival.get_bind().dialect.name
        if dialect == "postgresql":
            rival.execute(
                text("SELECT set_config('application_name', :name, true)"), {"name": app_name}
            )
            log.record("revoke", "revoke.named")
        elif not connection.connection.driver_connection.in_transaction:
            # `BEGIN IMMEDIATE` *is* the blocking statement here, so the signal has to
            # precede it; the engine evidence on this dialect is the caller's own probe.
            log.record("revoke", "revoke.sql_issued")
            issued.set()
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        if not issued.is_set():
            log.record("revoke", "revoke.sql_issued")
            issued.set()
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

    **And the engine is asked (round-3 I1).** Those two records are still not proof: a
    revoking lane that simply delayed its dispatch logs the same pair, which is how a
    reviewer passed this arm with the SQL held back. So on PostgreSQL 17 the revoking
    backend names itself and a third connection polls `pg_stat_activity` until it shows
    `wait_event_type = 'Lock'` with this write's `pg_backend_pid()` in
    `pg_blocking_pids(pid)` — and only then is the write released. On SQLite the engine's
    answer is `SQLITE_BUSY` from a second connection's `BEGIN IMMEDIATE`, taken while the
    write is parked and before the rival connection exists.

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
    hooks = lane_hooks(log, barrier, "post_perform", gate=gate)
    results: dict[str, object] = {}
    evidence: dict[str, object] = {"dialect": dialect}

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
        # **SQLite's probe is taken here, before the revoking connection exists.** That
        # engine has a single write lock, so a probe taken once the rival is also asking
        # for it could not say whose transaction answered busy. With the write parked at
        # position 4 it has already written, so RESERVED is held and the engine says so.
        if dialect == "sqlite":
            evidence["sqlite_probe"] = _sqlite_write_lock_probe(factory)
            log.record("revoke", f"revoke.sqlite_probe({evidence['sqlite_probe']})")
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
                "app_name": f"w6-race-revoker-{hooks.tag}",
            },
            daemon=True,
        )
        applier.start()
        if not issued.wait(timeout=BARRIER_TIMEOUT):
            log.record("revoke", "revoke.never_issued")
        # **The engine-observed probe, and the whole point of the arm (round-3 I1).** The
        # revoking statement is in flight and the write is still parked holding positions
        # 1-3, so PostgreSQL itself is asked whether that backend is waiting on a lock
        # *this write's backend* holds. A checkpoint saying the SQL was issued cannot make
        # that claim: a lane that delayed its dispatch logs the same thing.
        if dialect == "postgresql":
            evidence["holder_pid"] = hooks.pids.get("write")
            observed, samples = _await_lock_wait(
                factory,
                application_name=f"w6-race-revoker-{hooks.tag}",
                holder_pid=hooks.pids.get("write"),
            )
            evidence["pg_lock_wait"] = observed
            evidence["pg_samples"] = samples[-4:]
            log.record("revoke", f"revoke.lock_wait({observed is not None})")
        # Still necessary, no longer sufficient: a `committed` that fires inside this
        # window means the lock does not hold what §12.2 claims, so the timeout is the
        # pass and the event is the failure — recorded either way, then asserted, so a
        # different valid outcome fails loudly instead of hanging.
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
        # ...and **the engine said so**, which is the half round 3 was missing: on
        # PostgreSQL the revoking backend was reported waiting on a lock held by this
        # write's own backend; on SQLite a second connection could not take RESERVED.
        # `test_..._negative_control` below removes the serialization and requires this
        # same probe to come back empty, so it cannot be a predicate that always holds.
        _assert_contention_observed(evidence)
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
            # No partial rows: one revision means one contents row, never a revision
            # whose bytes are missing or a second set left behind by the loser.
            assert (
                db.scalar(select(func.count()).select_from(DeliveryDocumentRevisionContent))
                == 2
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
    # The park is a handshake with the revoking lane, so a lane released by its own gate
    # timeout is a failed construction here too, exactly as in arms (a) and (b).
    assert "gate.timeout" not in log.events("write"), log.entries
    assert results["write"].status_code == 200, results["write"].text
    assert log.order("write.committed") == ["write"], log.entries


# --------------------------------------------------------------------------- #
# §12.2 item 5 — the falsifying control for the late-revocation proof
# --------------------------------------------------------------------------- #


def _run_late_revocation_control(
    *,
    client,
    factory,
    log: CheckpointLog,
    barrier: threading.Barrier,
    gate: threading.Event,
    hooks: LaneHooks,
    kind: str,
    pid: int,
    document: dict,
    manager_id: int,
    csrf: str,
    hold_until_holder_leaves: bool = False,
) -> tuple[dict, dict]:
    """Drive the late-revocation **control**: a parked write and a revoking transaction.

    The revoking statements are issued from a second connection while the write lane is
    parked, the engine is asked whether that connection is blocked, and the park evidence
    is sampled through `_sample_holder_park` at the instant the revocation's `COMMIT` is
    observed — the same rule the holder/waiter controls use, with the revoking transaction
    as the "waiter". Nothing is asserted here, so the control and the meta-test that
    falsifies its evidence (`test_a_revocation_control_refuses_a_holder_gate_timeout`) run
    the *same* controller rather than two copies of it.

    `hold_until_holder_leaves` is for that meta-test only: it delays the revoking
    statements until the holder's bounded gate has expired and its request has ended, which
    is the state the r7 review reproduced — holder timeout → holder commit → revocation
    commit — and which the pre-fix control accepted.

    Returns `(results, evidence)`.
    """
    document_id = document["id"]
    dialect = _dialect(factory)
    app_name = f"w6-race-revoker-{hooks.tag}"
    results: dict[str, object] = {}
    evidence: dict[str, object] = {"dialect": dialect}

    def revoke():
        barrier.wait(timeout=BARRIER_TIMEOUT)
        if dialect == "sqlite":
            evidence["sqlite_probe"] = _sqlite_write_lock_probe(factory)
            log.record("revoke", f"revoke.sqlite_probe({evidence['sqlite_probe']})")
        if hold_until_holder_leaves:
            # Deterministic, not timed: wait for the holder's own checkpoints rather than
            # for a duration, so the revoking statement is provably issued against a lane
            # that has left its park.
            timed_out = log.await_event("write", "gate.timeout", timeout=BARRIER_TIMEOUT)
            log.record("revoke", f"revoke.held_for_gate_timeout({timed_out})")
            ended = log.await_event("write", "lane.finished", timeout=JOIN_TIMEOUT, prefix=True)
            log.record("revoke", f"revoke.held_for_holder_finish({ended})")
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
                "app_name": app_name,
            },
            daemon=True,
        )
        applier.start()
        if not issued.wait(timeout=BARRIER_TIMEOUT):
            log.record("revoke", "revoke.never_issued")
        if dialect == "postgresql":
            evidence["holder_pid"] = hooks.pids.get("write")
            observed, samples = _await_lock_wait(
                factory,
                application_name=app_name,
                holder_pid=hooks.pids.get("write"),
                timeout=CONTROL_LOCK_WAIT_TIMEOUT,
            )
            evidence["pg_lock_wait"] = observed
            evidence["pg_samples"] = samples[-4:]
        blocked = not committed.wait(timeout=BLOCKED_PROBE_SECONDS)
        log.record("revoke", f"revoke.blocked({blocked})")
        # **Sampled here, before `gate.set()` releases the holder** (r7 Minor #1). "The
        # revocation committed while nothing held it" is a claim about this instant: a
        # holder whose gate expired has already run on, taken its locks and quite possibly
        # committed first, and a revocation that then lands says nothing at all.
        evidence.update(_sample_holder_park(log, "write", waiter_finished=not blocked))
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
                    key=f"control-{kind}",
                    lane="write",
                    csrf=csrf,
                ),
            ),
            daemon=True,
        ),
        threading.Thread(target=revoke, daemon=True),
    ]
    _join(threads, log, barrier)
    return results, evidence


@pytest.mark.parametrize("kind", ("deactivate", "membership"))
def test_s12_2_5b_negative_control_without_the_locks_nothing_holds_the_revocation(
    revocation_env, lane_hooks, kind
):
    """**The proof above must be able to fail, so here it does.**

    `deactivate` is held back by position 1 (`FOR SHARE` on the actor's `users` row) and
    `membership` by position 2 (the `delivery_projects` row), so between them the control
    covers both locks the serialized arms rely on. With those statements removed the
    revoking transaction must commit **inside** the window and the engine must report no
    wait at all — if the probe still claimed contention it would be a predicate that
    always holds, which is no evidence.

    **How the switch differs by engine, and why.** PostgreSQL takes its locks in
    `lock_users`/`lock_project`, so a test-only monkeypatch can simply not issue them and
    the write stays parked at position 4 with nothing held. SQLite's write lock is
    engine-wide and taken by *every* write statement, so it cannot be removed at all;
    there the falsifying construction is the same claim from the other side — park the
    lane at `pre_lock`, before it has issued any write, and the second connection's
    `BEGIN IMMEDIATE` then succeeds. Production code is untouched either way.

    What the control also shows on PostgreSQL is *why* the locks are there: with them
    gone the write commits 200 on an account that was deactivated, or on a membership
    that was deleted, while it was in flight. That is the control's construction, **not**
    a finding about the shipped code, which takes both locks.

    **And the holder has to have been parked the whole time** (r7 Minor #1). "The
    revocation committed inside the window" was read off `revoke.blocked(False)` alone,
    which a holder whose bounded `gate.wait` had expired also produces: it runs on, takes
    its locks, commits — and the revocation then lands freely a moment later. So this
    control goes through exactly the rule the holder/waiter controls use,
    `_assert_waiter_finished_while_held`, with the revoking transaction as the waiter: the
    gate must not have timed out, and the holder must still have been parked (no
    `write.commit_issued`, no `lane.finished`) at the instant the revocation's `COMMIT` was
    seen. `test_a_revocation_control_refuses_a_holder_gate_timeout` drives this same
    controller with a 50 ms gate and proves the check fires.
    """
    client, factory, _settings, pid, document, manager_id = revocation_env
    dialect = _dialect(factory)
    csrf = cookie_login(client, "manager")

    position = "post_perform" if dialect == "postgresql" else "pre_lock"
    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(
        log, barrier, position, gate=gate, remove_locks=dialect == "postgresql"
    )

    results, evidence = _run_late_revocation_control(
        client=client,
        factory=factory,
        log=log,
        barrier=barrier,
        gate=gate,
        hooks=hooks,
        kind=kind,
        pid=pid,
        document=document,
        manager_id=manager_id,
        csrf=csrf,
    )

    finished = log.finished()
    assert set(finished) == {"write", "revoke"}, finished
    assert "revoke.never_issued" not in log.events("revoke"), log.entries
    assert "revoke.applier_alive" not in log.events("revoke"), log.entries
    assert "revoke.committed" in log.events("revoke"), log.entries

    # **The falsification.** Nothing held the revoking statement back...
    assert "revoke.blocked(False)" in log.events("revoke"), (log.entries, evidence)
    # ...and it got that far while the write was still parked on its locks, which is the
    # half `revoke.blocked(False)` cannot state on its own: a holder released by its own
    # gate timeout produces the very same record.
    _assert_waiter_finished_while_held(evidence, log)
    # ...and the engine agrees: no `Lock` wait on PostgreSQL, RESERVED free on SQLite.
    _assert_contention_not_observed(evidence)
    # The probe used in the proof is the same code path, so it is now shown to be able
    # to come back empty. Assert it would have failed the proof's own check.
    with pytest.raises(AssertionError):
        _assert_contention_observed(evidence)

    if dialect == "postgresql":
        # The guarantee the locks buy, visibly gone: the write committed anyway.
        assert results["write"].status_code == 200, results["write"].text
        assert "write.committed" in log.events("write"), log.entries
    else:
        # Parked before position 1, this is §12.2(a): the revocation lands first and the
        # write is refused with nothing committed.
        assert results["write"].status_code == REVOCATIONS[kind][1], results["write"].text
        assert log.order("write.committed") == [], log.entries


# --------------------------------------------------------------------------- #
# §12.2 item 1, engine-observed — two concurrent writers on one validator
# --------------------------------------------------------------------------- #


def _require_pg_for_a_cookie_holder_waiter_race(factory) -> None:
    """A cookie-session lane cannot be **served at all** on SQLite while another
    transaction holds the engine-wide write lock, so a holder/waiter construction on the
    decision routes is PostgreSQL-only. Skipped, with the reason, rather than weakened.

    `touch_session` (`backend/app/platform/sessions.py:167-169`) stamps `last_used_at` and
    **commits** on *every* cookie-authenticated request. With a lane parked at position 2
    that write cannot proceed, so the waiter's auth dependency raises `OperationalError`
    long before it reaches the runner's locks — the request 500s instead of reaching the
    412 §12.2 item 1 documents. The decision routes are cookie-session-only by contract,
    so there is no bearer variant of this pair.

    SQLite's serialization evidence for this race is therefore carried by two other arms
    in this file, neither of which is skipped:

    - `test_s12_2_1_approve_and_reject_racing_on_one_validator`, whose lanes park
      **symmetrically** before position 1 — both authenticate before either locks — and
      whose loser is asserted to reach position 1 only after the winner's `COMMIT` was
      issued;
    - `test_upload_and_archive_race_with_the_wait_observed_from_the_engine`, the same
      single-winner claim with the `SQLITE_BUSY` probe, which authenticates by bearer
      token and so performs no write before the runner.
    """
    if _dialect(factory) != "postgresql":
        pytest.skip(
            "cookie-session lanes cannot be served while SQLite's engine-wide write lock "
            "is held (touch_session commits on every cookie request); see this helper's "
            "docstring for the arms that carry the SQLite evidence"
        )


def _decision_lanes(client, pid, document_id, revision_id, csrf, *, version=5):
    """`(approve, reject)` callables racing on one revision under one `If-Match`.

    Distinct `Idempotency-Key`s, exactly as §12.2 item 1 requires: a shared key would
    make the loser a *replay* of the winner and test nothing.
    """

    def call(lane: str, decision: str):
        return client.post(
            f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision_id}/decision",
            json={"decision": decision, "note": "racing" if decision == "rejected" else ""},
            headers={
                "If-Match": f'"{version}"',
                "Idempotency-Key": f"observed-{lane}",
                "X-CSRF-Token": csrf,
                LANE_HEADER: lane,
            },
        )

    return (lambda: call("approve", "approved"), lambda: call("reject", "rejected"))


def test_s12_2_1_the_engine_shows_the_loser_waiting_on_the_winners_lock(race_env, lane_hooks):
    """§12.2 item 1 again, with the **wait itself** observed from the engine.

    `test_s12_2_1_approve_and_reject_racing_on_one_validator` above parks both lanes
    symmetrically and reads the single winner off the commit log, which is the outcome
    half. It cannot say the loser was *held back* by the winner: a second lane that was
    merely scheduled later produces the same records. So this arm fixes the roles — the
    approver parks at position 2 holding the `delivery_projects` row, the rejecter is set
    running into it — and then asks the server, while the holder is still parked:

    - **PostgreSQL 17**: the rejecter's named backend shows `wait_event_type = 'Lock'`
      and `pg_blocking_pids(pid)` contains the approver's `pg_backend_pid()`.
    - **SQLite**: a second connection cannot take RESERVED (`SQLITE_BUSY`), the only
      serialization that engine has.

    Only then is the approver released. Outcome per §12.2: the winner's CAS bumps 5 → 6
    and answers 200, the loser's matches 0 rows and answers **412 `VERSION_CONFLICT`**
    (§10 puts a stale validator ahead of every business refusal), exactly one approval
    row, and no audit or receipt row from the loser.

    PostgreSQL only — see `_require_pg_for_a_cookie_holder_waiter_race` for why, and for
    the two arms that carry SQLite's evidence for the same claim.
    """
    client, factory, settings, pid = race_env
    _require_pg_for_a_cookie_holder_waiter_race(factory)
    document_id, revision_id = _version_five_document(client, settings, pid)
    csrf = cookie_login(client, "admin")

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(log, barrier, "post_lock", gate=gate, park_lanes=("approve",))
    approve, reject = _decision_lanes(client, pid, document_id, revision_id, csrf)

    results, evidence = _run_observed_race(
        factory=factory,
        hooks=hooks,
        log=log,
        barrier=barrier,
        gate=gate,
        holder="approve",
        waiter="reject",
        holder_call=approve,
        waiter_call=reject,
    )

    assert evidence.get("barrier") != "broken", evidence
    assert evidence["waiter_reached_locks"] is True, (evidence, log.entries)
    # The probe has to have been taken while the holder was *parked*, so a holder released
    # by its own gate timeout fails this arm instead of quietly changing what it observed.
    assert evidence["holder_gate_timed_out"] is False, (evidence, log.entries)
    _assert_contention_observed(evidence)

    finished = _assert_lanes_clean(log, results, ("approve", "reject"), parked=("approve",))
    assert finished == {"approve": "200", "reject": "412"}, (finished, evidence)
    envelope(results["reject"], 412, code="VERSION_CONFLICT")
    assert results["approve"].headers["ETag"] == '"6"'

    # Commits and rows, attributed (I9): only the approver committed, and the rejecter's
    # transaction inserted nothing at all — no approval, no audit row, no receipt.
    assert log.order("write.committed") == ["approve"], log.entries
    assert {"DeliveryDocumentApproval", "AuditLog", "IdempotencyRecord"} <= _flushed(
        log, "approve"
    ), log.entries
    assert _flushed(log, "reject") == set(), log.entries

    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)) == 1
        approval = db.scalars(select(DeliveryDocumentApproval)).one()
        assert approval.revision_id == revision_id
        assert approval.decision == "approved"
        assert db.get(DeliveryDocument, document_id).version == 6, "the CAS bumped once"
        assert (
            db.scalar(
                select(func.count())
                .select_from(IdempotencyRecord)
                .where(IdempotencyRecord.key == "observed-reject")
            )
            == 0
        ), "the loser stored no receipt"


def test_s12_2_1_negative_control_without_the_project_lock_no_wait_is_observed(
    race_env, lane_hooks
):
    """The falsifying control for the arm above: remove the serialization, lose the proof.

    With `lock_users` and `lock_project` monkeypatched away for the hooked lanes, the
    rejecter no longer meets anything the approver holds, and the probe must come back
    empty on both engines. The **outcome** still holds — the conditional
    `UPDATE … WHERE version = 5` is a second, independent guard, so there is still
    exactly one winner — which is the point: a passing single-winner assertion is not
    evidence of *blocking*, and only the probe can be.

    Paired with the arm it falsifies, so it is skipped on SQLite for the same reason.
    """
    client, factory, settings, pid = race_env
    _require_pg_for_a_cookie_holder_waiter_race(factory)
    document_id, revision_id = _version_five_document(client, settings, pid)
    csrf = cookie_login(client, "admin")

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(
        log, barrier, "post_lock", gate=gate, park_lanes=("approve",), remove_locks=True
    )
    approve, reject = _decision_lanes(client, pid, document_id, revision_id, csrf)

    results, evidence = _run_observed_race(
        factory=factory,
        hooks=hooks,
        log=log,
        barrier=barrier,
        gate=gate,
        holder="approve",
        waiter="reject",
        holder_call=approve,
        waiter_call=reject,
        lock_wait_timeout=CONTROL_LOCK_WAIT_TIMEOUT,
        wait_for_waiter_finish=True,
    )

    assert evidence["waiter_reached_locks"] is True, (evidence, log.entries)
    assert "write.locks_removed" in log.events("reject"), log.entries
    assert "write.project_lock_removed" in log.events("reject"), log.entries
    # The rejecter ran to completion while the approver was still parked, which is the
    # plainest statement that nothing was holding it — and the approver's being *parked*
    # at that instant is asserted, not assumed.
    _assert_waiter_finished_while_held(evidence, log)
    _assert_contention_not_observed(evidence)
    with pytest.raises(AssertionError):
        _assert_contention_observed(evidence)

    finished = _assert_lanes_clean(log, results, ("approve", "reject"), parked=("approve",))
    assert sorted(finished.values()) == ["200", "412"], (finished, evidence)
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)) == 1


# --------------------------------------------------------------------------- #
# A second concurrent-writer pair — revision upload against archive
# --------------------------------------------------------------------------- #


def _upload_and_archive_lanes(client, settings, pid, document_id, *, version):
    """`(upload, archive)` callables, both legal on a live document at `version`.

    Two *different* writes on one aggregate, so the pair exercises the serialization
    point rather than one route against itself: both take `If-Match`, both bump the
    document's `version` through the same CAS, and §10 therefore answers the loser 412.
    """

    def upload():
        return _revision_upload(
            client,
            pid,
            document_id,
            version=version,
            key="observed-upload",
            lane="upload",
            bearer=headers(settings, "admin"),
        )

    def archive():
        sent = upload_headers(
            settings,
            "admin",
            content_type="application/json",
            key="observed-archive",
            if_match=version,
        )
        sent[LANE_HEADER] = "archive"
        return client.post(f"{PREFIX}/{pid}/documents/{document_id}/archive", headers=sent)

    return upload, archive


def test_upload_and_archive_race_with_the_wait_observed_from_the_engine(race_env, lane_hooks):
    """A revision upload and an archive racing on one document, serialization observed.

    The uploader parks at position 2 holding the project row; the archiver runs into it
    and the engine is asked to confirm the wait before the uploader is released. Outcome:
    the uploader's CAS bumps 1 → 2 and answers 200 with `ETag: "2"`, the archiver's
    matches 0 rows and answers **412 `VERSION_CONFLICT`**, the document stays live
    (`archived_at is None`), and there is exactly one new revision, one contents row and
    one audit row — with none of the archiver's.
    """
    client, factory, settings, pid = race_env
    created, _ = create_document(client, settings, pid, key="race-upload-archive")
    document_id = created["document"]["id"]
    assert created["document"]["version"] == 1

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(log, barrier, "post_lock", gate=gate, park_lanes=("upload",))
    upload, archive = _upload_and_archive_lanes(client, settings, pid, document_id, version=1)

    results, evidence = _run_observed_race(
        factory=factory,
        hooks=hooks,
        log=log,
        barrier=barrier,
        gate=gate,
        holder="upload",
        waiter="archive",
        holder_call=upload,
        waiter_call=archive,
    )

    assert evidence.get("barrier") != "broken", evidence
    assert evidence["waiter_reached_locks"] is True, (evidence, log.entries)
    # Same rule as the controls, from the other side: the engine's answer counts only
    # because the uploader was still parked when it was given.
    assert evidence["holder_gate_timed_out"] is False, (evidence, log.entries)
    _assert_contention_observed(evidence)

    finished = _assert_lanes_clean(log, results, ("upload", "archive"), parked=("upload",))
    assert finished == {"upload": "200", "archive": "412"}, (finished, evidence)
    envelope(results["archive"], 412, code="VERSION_CONFLICT")
    assert results["upload"].headers["ETag"] == '"2"'

    assert log.order("write.committed") == ["upload"], log.entries
    assert _flushed(log, "archive") == set(), log.entries

    with factory() as db:
        document = db.get(DeliveryDocument, document_id)
        assert document.version == 2, "one CAS, one bump"
        assert document.archived_at is None, "the loser's effect never landed"
        assert (
            db.scalar(
                select(func.count())
                .select_from(DeliveryDocumentRevision)
                .where(DeliveryDocumentRevision.document_id == document_id)
            )
            == 2
        )
        assert (
            db.scalar(select(func.count()).select_from(DeliveryDocumentRevisionContent)) == 2
        ), "no revision without its bytes"
        for action, expected in (
            ("delivery.document.revision_added", 1),
            ("delivery.document.archived", 0),
        ):
            assert (
                db.scalar(
                    select(func.count()).select_from(AuditLog).where(AuditLog.action == action)
                )
                == expected
            ), action


def test_upload_and_archive_race_negative_control_observes_no_wait(race_env, lane_hooks):
    """The falsifying control for the upload/archive pair, same switch and same shape."""
    client, factory, settings, pid = race_env
    created, _ = create_document(client, settings, pid, key="control-upload-archive")
    document_id = created["document"]["id"]

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(
        log, barrier, "post_lock", gate=gate, park_lanes=("upload",), remove_locks=True
    )
    upload, archive = _upload_and_archive_lanes(client, settings, pid, document_id, version=1)

    results, evidence = _run_observed_race(
        factory=factory,
        hooks=hooks,
        log=log,
        barrier=barrier,
        gate=gate,
        holder="upload",
        waiter="archive",
        holder_call=upload,
        waiter_call=archive,
        lock_wait_timeout=CONTROL_LOCK_WAIT_TIMEOUT,
        wait_for_waiter_finish=True,
    )

    assert evidence["waiter_reached_locks"] is True, (evidence, log.entries)
    _assert_waiter_finished_while_held(evidence, log)
    _assert_contention_not_observed(evidence)
    with pytest.raises(AssertionError):
        _assert_contention_observed(evidence)

    finished = _assert_lanes_clean(log, results, ("upload", "archive"), parked=("upload",))
    assert sorted(finished.values()) == ["200", "412"], (finished, evidence)


#: A gate wait nothing can satisfy: both controllers set the gate only *after* the
#: competing lane has finished (`_run_observed_race` in its `finally`,
#: `_run_late_revocation_control` after the blocked-probe window), so a park placed before
#: that point always times out.
IMPOSSIBLE_GATE_TIMEOUT = 0.05


def test_a_holder_gate_timeout_is_not_waiter_finished_while_held(race_env, lane_hooks):
    """r6 Minor #2: shorten the holder's gate and the controls' own check must now fail.

    The negative controls assert "the waiter ran to completion *while the holder was
    held*". Before this round that was read off the waiter's `lane.finished` alone, so a
    holder whose `gate.wait` had expired — released, locks taken, very possibly committed
    first — still produced `waiter_finished_while_held = True`. This arm reproduces that
    state on purpose and asserts the evidence is refused.

    Construction, deterministic rather than timed: the uploader parks at position 2 with
    a 50 ms gate that nothing sets until cleanup, so it **always** records `gate.timeout`
    and runs on; it commits (1 → 2), the archiver — held behind its locks until then —
    unblocks and answers 412. So `waiter_finished` is `True`, exactly what the pre-fix
    control asserted, while the holder was demonstrably not parked at that moment.

    The locks are deliberately left in place (this is the *proof* arm's shape, not the
    control's): what is under test is the evidence this driver builds, and with the locks
    removed the two lanes would genuinely overlap on SQLite's single write lock. The
    engine probe is not asserted here for the same reason.
    """
    client, factory, settings, pid = race_env
    created, _ = create_document(client, settings, pid, key="gate-timeout-upload-archive")
    document_id = created["document"]["id"]
    assert created["document"]["version"] == 1

    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(
        log,
        barrier,
        "post_lock",
        gate=gate,
        gate_timeout=IMPOSSIBLE_GATE_TIMEOUT,
        park_lanes=("upload",),
    )
    upload, archive = _upload_and_archive_lanes(client, settings, pid, document_id, version=1)

    results, evidence = _run_observed_race(
        factory=factory,
        hooks=hooks,
        log=log,
        barrier=barrier,
        gate=gate,
        holder="upload",
        waiter="archive",
        holder_call=upload,
        waiter_call=archive,
        lock_wait_timeout=CONTROL_LOCK_WAIT_TIMEOUT,
        wait_for_waiter_finish=True,
    )

    # The holder really did leave its park on the timeout, and the waiter really did
    # finish — the two facts the pre-fix control could not tell apart.
    assert "gate.timeout" in log.events("upload"), log.entries
    assert evidence["holder_gate_timed_out"] is True, evidence
    assert evidence["waiter_finished"] is True, (evidence, log.entries)

    # The check now refuses it, and says why.
    assert evidence["waiter_finished_while_held"] is False, evidence
    with pytest.raises(AssertionError, match="gate timed out"):
        _assert_waiter_finished_while_held(evidence, log)

    # Both lanes still ended cleanly, so this arm fails on the evidence rather than on a
    # lane that crashed: the holder committed first and the archiver's If-Match went stale.
    finished = _assert_lanes_clean(log, results, ("upload", "archive"), parked=("upload",))
    assert finished == {"upload": "200", "archive": "412"}, (finished, evidence)


@pytest.mark.parametrize("kind", ("deactivate", "membership"))
def test_a_revocation_control_refuses_a_holder_gate_timeout(revocation_env, lane_hooks, kind):
    """r7 Minor #1: the same proof for the **late-revocation** controls, which had their
    own ordering check and accepted exactly this state.

    The review's reproduction, reproduced: shorten the holder's gate to 50 ms and delay the
    revoking statements until the holder has run on and ended, so the real ordering is
    *holder timeout → holder commit → revocation commit*. Everything the pre-fix control
    asserted still passes on that state — the revocation committed inside its window
    (`revoke.blocked(False)`), the engine reported no contention, and the revocation is
    recorded after `revoke.sql_issued` — which is why those checks were not enough.

    The delay is deterministic rather than timed: the revoking lane waits on the holder's
    own `gate.timeout` and `lane.finished` checkpoints, so the statements are provably
    issued against a lane that is no longer parked. Everything else is the control's own
    controller, called with the control's own engine switch, so what is under test is the
    evidence `_run_late_revocation_control` builds and not a second copy of it.
    """
    client, factory, _settings, pid, document, manager_id = revocation_env
    dialect = _dialect(factory)
    csrf = cookie_login(client, "manager")

    position = "post_perform" if dialect == "postgresql" else "pre_lock"
    log = CheckpointLog()
    barrier = threading.Barrier(2)
    gate = threading.Event()
    hooks = lane_hooks(
        log,
        barrier,
        position,
        gate=gate,
        gate_timeout=IMPOSSIBLE_GATE_TIMEOUT,
        remove_locks=dialect == "postgresql",
    )

    results, evidence = _run_late_revocation_control(
        client=client,
        factory=factory,
        log=log,
        barrier=barrier,
        gate=gate,
        hooks=hooks,
        kind=kind,
        pid=pid,
        document=document,
        manager_id=manager_id,
        csrf=csrf,
        hold_until_holder_leaves=True,
    )

    # The construction landed: the holder left its park on the timeout and the revocation
    # was held until it had, so the write won the race it was supposed to be parked for.
    assert "gate.timeout" in log.events("write"), log.entries
    assert "revoke.held_for_gate_timeout(True)" in log.events("revoke"), log.entries
    assert "revoke.held_for_holder_finish(True)" in log.events("revoke"), log.entries
    assert results["write"].status_code == 200, results["write"].text

    # **Everything the pre-fix control checked still passes here.** That is the finding.
    assert "revoke.blocked(False)" in log.events("revoke"), (log.entries, evidence)
    assert "revoke.committed" in log.events("revoke"), log.entries
    assert "revoke.never_issued" not in log.events("revoke"), log.entries
    assert _strictly_before(
        log, ("revoke", "revoke.sql_issued"), ("revoke", "revoke.committed")
    ), log.entries
    _assert_contention_not_observed(evidence)

    # The ordering the control exists to rule out, read off the log: the holder's `COMMIT`
    # was on its way before the revocation landed, so nothing about this says the locks
    # were absent — it says the park was.
    assert _strictly_before(
        log, ("write", "gate.timeout"), ("write", "write.commit_issued")
    ), log.entries
    assert _strictly_before(
        log, ("write", "write.commit_issued"), ("revoke", "revoke.committed")
    ), log.entries

    # And the shared rule refuses it, by name.
    assert evidence["holder_gate_timed_out"] is True, evidence
    assert evidence["waiter_finished"] is True, (evidence, log.entries)
    assert evidence["holder_parked_at_waiter_finish"] is False, evidence
    assert evidence["holder_left_park_by"], evidence
    assert evidence["waiter_finished_while_held"] is False, evidence
    with pytest.raises(AssertionError, match="gate timed out"):
        _assert_waiter_finished_while_held(evidence, log)

    # Both lanes ended cleanly, so this arm fails on the evidence and not on a crash.
    finished = log.finished()
    assert set(finished) == {"write", "revoke"}, finished
    assert "revoke.applier_alive" not in log.events("revoke"), log.entries
    assert not isinstance(results["write"], BaseException), results["write"]
