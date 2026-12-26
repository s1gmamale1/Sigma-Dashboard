"""Tiny in-process sliding-window rate limiter for the login endpoints.

One uvicorn process (launchd) → in-memory state is sufficient; revisit only if
the app ever runs multi-process (see WISHLIST: slowapi).

Admission is a **reservation**, not a check: `reserve()` spends a slot under the
lock *before* authentication runs and hands back a token, and a login that turns
out to be valid refunds its slot with `release()`. Checking the budget first and
charging the failure afterwards (the shape this replaces) admits every attempt
that arrives while the first one is still inside bcrypt, so twenty concurrent
wrong-password attempts all reach the password check instead of five.

Only *failed* logins end up spending the budget, because a valid one is refunded.
A user signing in correctly all day therefore never locks themselves out, while
five wrong passwords in a window still block the sixth attempt (valid
credentials included).

Every call prunes timestamps that fell out of the window and drops client keys
left empty, so the table stays proportional to the clients active *now* rather
than to every client ever seen. The sweep is O(active keys) against a
bcrypt-bound endpoint, so its cost is not measurable here.
"""

import time
from collections import deque
from itertools import count
from threading import Lock

WINDOW_SECONDS = 60.0
MAX_ATTEMPTS = 5

# Per client: the reservations still inside the window, as (timestamp, token).
# The token identifies one reservation so a refund cannot free somebody else's.
_failures: dict[str, deque[tuple[float, int]]] = {}
_tokens = count(1)
_lock = Lock()


def _prune(now: float) -> None:
    """Drop expired timestamps and empty client keys. Callers must hold `_lock`."""
    for key in list(_failures):
        window = _failures[key]
        while window and now - window[0][0] > WINDOW_SECONDS:
            window.popleft()
        if not window:
            del _failures[key]


def reserve(key: str) -> int | None:
    """Spend one slot of `key`'s budget up front; returns a refund token, or None.

    None means the window is already full and the caller must refuse the request
    *without* authenticating. A returned token must be passed to `release()` if
    and only if the login proves valid; a failed login simply keeps the slot.
    """
    now = time.monotonic()
    with _lock:
        _prune(now)
        if len(_failures.get(key, ())) >= MAX_ATTEMPTS:
            return None
        token = next(_tokens)
        _failures.setdefault(key, deque()).append((now, token))
        return token


def release(key: str, token: int) -> None:
    """Refund the reservation `token` (a valid login). Unknown/expired tokens are a no-op."""
    now = time.monotonic()
    with _lock:
        window = _failures.get(key)
        if window is not None:
            for entry in window:
                if entry[1] == token:
                    window.remove(entry)
                    break
        _prune(now)


def allow(key: str) -> bool:
    """True while `key` has failure budget left in the current window (records nothing).

    Read-only probe kept for callers that only report state; login admission must
    use `reserve()` so the check and the charge cannot be interleaved.
    """
    now = time.monotonic()
    with _lock:
        _prune(now)
        return len(_failures.get(key, ())) < MAX_ATTEMPTS


def record_failure(key: str) -> None:
    """Charge one failed login attempt to `key` with no refund token."""
    now = time.monotonic()
    with _lock:
        _prune(now)
        _failures.setdefault(key, deque()).append((now, next(_tokens)))


def reset() -> None:
    with _lock:
        _failures.clear()
