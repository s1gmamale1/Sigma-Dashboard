"""Tiny in-process sliding-window rate limiter for the login endpoints.

One uvicorn process (launchd) → in-memory state is sufficient; revisit only if
the app ever runs multi-process (see WISHLIST: slowapi).

Admission is a **reservation**, not a check: `reserve()` claims a slot under the
lock *before* authentication runs and hands back a token, which the caller must
settle exactly once — `fail()` if the login turned out to be bad, `release()`
otherwise. Checking the budget first and charging the failure afterwards (the shape
this replaces) admits every attempt that arrives while the first one is still inside
bcrypt, so twenty concurrent wrong-password attempts all reach the password check
instead of five.

A client's window holds two different things, and that distinction is the point:

* `confirmed_failures` — timestamps of attempts that **are** failures. Five of these
  inside the window is the lockout, and nothing else is.
* `pending` — reservations still inside the password check, outcome unknown.

An earlier version charged pending reservations as failures, so six concurrent
*valid* logins locked the client out on the sixth with zero failures on record.
Pending attempts now only *delay* admission: while confirmed failures plus in-flight
attempts fill the budget, `reserve()` waits on `_settled` for those attempts to
resolve instead of refusing, then re-checks. It refuses only once the confirmed
failures alone fill the budget. So a correct password is never turned away by other
correct passwords, while five wrong ones in a window still block the sixth attempt
(valid credentials included).

Every call prunes timestamps that fell out of the window and drops client keys left
empty — no confirmed failures and nothing in flight — so the table stays proportional
to the clients active *now* rather than to every client ever seen. The sweep is
O(active keys) against a bcrypt-bound endpoint, so its cost is not measurable here.
"""

import time
from collections import deque
from itertools import count
from threading import Condition, Lock

WINDOW_SECONDS = 60.0
MAX_ATTEMPTS = 5
# Callers settle their reservation in a `finally`, so a reservation that never settles
# means the process is broken, not busy. Cap the wait so a request fails closed (429)
# instead of parking a worker thread forever.
SETTLE_TIMEOUT_SECONDS = 30.0


class _Window:
    """One client's budget: confirmed failures in the window, plus attempts in flight."""

    __slots__ = ("confirmed_failures", "pending")

    def __init__(self) -> None:
        self.confirmed_failures: deque[float] = deque()
        # Reservation tokens rather than a bare count: membership is what makes settling
        # idempotent per token, so the `finally: release(...)` that backstops the login
        # routes cannot refund an attempt already charged as a failure.
        self.pending: set[int] = set()

    @property
    def spent(self) -> bool:
        """True when the confirmed failures alone fill the budget (a real lockout)."""
        return len(self.confirmed_failures) >= MAX_ATTEMPTS

    @property
    def full(self) -> bool:
        """True when failures plus in-flight attempts leave no slot to claim right now."""
        return len(self.confirmed_failures) + len(self.pending) >= MAX_ATTEMPTS

    @property
    def empty(self) -> bool:
        return not self.confirmed_failures and not self.pending


_windows: dict[str, _Window] = {}
_tokens = count(1)
_lock = Lock()
# Signalled whenever a reservation settles, so `reserve()` can wait for in-flight
# attempts to resolve rather than guessing their outcome.
_settled = Condition(_lock)


def _prune(now: float) -> None:
    """Drop expired failures and empty client keys. Callers must hold `_lock`."""
    for key in list(_windows):
        window = _windows[key]
        failures = window.confirmed_failures
        while failures and now - failures[0] > WINDOW_SECONDS:
            failures.popleft()
        if window.empty:
            del _windows[key]


def reserve(key: str) -> int | None:
    """Claim one slot of `key`'s budget up front; returns a token to settle, or None.

    None means the client is locked out by *confirmed* failures and the caller must
    refuse the request without authenticating. A token must be settled exactly once:
    `fail()` when the login proved bad, `release()` when it proved good or when the
    attempt died of something that is not the client's fault.

    When the budget is filled by attempts that are merely in flight, this blocks until
    they settle: their outcome is what decides whether this attempt is refused (they
    failed, the budget is gone) or admitted (they were valid logins and refunded).
    """
    with _settled:
        deadline = time.monotonic() + SETTLE_TIMEOUT_SECONDS
        while True:
            now = time.monotonic()
            _prune(now)
            window = _windows.get(key)
            if window is None:
                break
            if window.spent:
                return None  # locked out on confirmed failures alone
            if not window.full:
                break
            remaining = deadline - now
            if remaining <= 0:
                return None  # in-flight attempts never settled: fail closed
            _settled.wait(remaining)
        token = next(_tokens)
        _windows.setdefault(key, _Window()).pending.add(token)
        return token


def _settle(key: str, token: int, failed: bool) -> bool:
    """Finish reservation `token`: free its slot, and charge a failure if `failed`.

    Idempotent per token — the first call removes it from `pending`; a later one (the
    `finally` that backstops a leak) finds it gone and does nothing. Returns whether
    this call was the one that settled it.
    """
    with _settled:
        # Read the clock *inside* the lock: a timestamp taken outside it can be older
        # than one a thread that got the lock first already appended, and `_prune`
        # stops at the first in-window entry, so an out-of-order head would pin every
        # later failure in the deque and keep the key locked out past its window.
        now = time.monotonic()
        window = _windows.get(key)
        if window is None or token not in window.pending:
            return False
        window.pending.discard(token)
        if failed:
            window.confirmed_failures.append(now)
        _prune(now)
        _settled.notify_all()
        return True


def release(key: str, token: int) -> None:
    """Settle `token` without charging it: the slot is refunded (a valid login)."""
    _settle(key, token, failed=False)


def fail(key: str, token: int) -> None:
    """Settle `token` as a failed login: the slot is freed and the failure recorded."""
    _settle(key, token, failed=True)


def allow(key: str) -> bool:
    """True while `key` has *confirmed-failure* budget left in the window (records nothing).

    Read-only probe kept for callers that only report state; login admission must use
    `reserve()` so the check and the charge cannot be interleaved.
    """
    with _settled:
        now = time.monotonic()  # a clock read stale by the lock wait under-prunes
        _prune(now)
        window = _windows.get(key)
        return window is None or not window.spent


def record_failure(key: str) -> None:
    """Charge one failed login to `key` outside the reservation flow (no token)."""
    with _settled:
        now = time.monotonic()  # inside the lock, for the same reason as `_settle`
        _prune(now)
        _windows.setdefault(key, _Window()).confirmed_failures.append(now)
        _settled.notify_all()


def snapshot() -> dict[str, tuple[int, int]]:
    """Per active client key: (confirmed failures in the window, attempts in flight)."""
    with _settled:
        now = time.monotonic()  # as in `allow()`: prune against the time we hold the lock
        _prune(now)
        return {
            key: (len(window.confirmed_failures), len(window.pending))
            for key, window in _windows.items()
        }


def reset() -> None:
    """Forget every window and wake anything waiting on one (used between tests)."""
    with _settled:
        _windows.clear()
        _settled.notify_all()
