"""Tiny in-process sliding-window rate limiter for the login endpoints.

One uvicorn process (launchd) → in-memory state is sufficient; revisit only if
the app ever runs multi-process (see WISHLIST: slowapi).

Only *failed* logins spend the budget: `allow()` just reads the window, and the
caller records a failure after authentication fails. A user signing in correctly
all day therefore never locks themselves out, while five wrong passwords in a
window still block the sixth attempt (valid credentials included).

Every call prunes timestamps that fell out of the window and drops client keys
left empty, so the table stays proportional to the clients active *now* rather
than to every client ever seen. The sweep is O(active keys) against a
bcrypt-bound endpoint, so its cost is not measurable here.
"""

import time
from collections import deque
from threading import Lock

WINDOW_SECONDS = 60.0
MAX_ATTEMPTS = 5

_failures: dict[str, deque[float]] = {}
_lock = Lock()


def _prune(now: float) -> None:
    """Drop expired timestamps and empty client keys. Callers must hold `_lock`."""
    for key in list(_failures):
        window = _failures[key]
        while window and now - window[0] > WINDOW_SECONDS:
            window.popleft()
        if not window:
            del _failures[key]


def allow(key: str) -> bool:
    """True while `key` has failure budget left in the current window (records nothing)."""
    now = time.monotonic()
    with _lock:
        _prune(now)
        return len(_failures.get(key, ())) < MAX_ATTEMPTS


def record_failure(key: str) -> None:
    """Charge one failed login attempt to `key`."""
    now = time.monotonic()
    with _lock:
        _prune(now)
        _failures.setdefault(key, deque()).append(now)


def reset() -> None:
    with _lock:
        _failures.clear()
