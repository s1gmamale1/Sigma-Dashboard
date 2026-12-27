"""One bound on every `{..._id}` path parameter the platform routers accept.

Every delivery and platform-read id column is a 32-bit `Integer` on both engines, so
an id past `2**31-1` cannot name a row that exists. Handed to the driver anyway it is
not a lookup miss but a cast failure: PostgreSQL answers
`NumericValueOutOfRange`, SQLAlchemy raises `DataError`, and a route whose whole job
is to say "no such object" ends as a 500 — and a 500 is a signal the generic 404
exists to withhold (QA minor, `concurrency.py:279`).

So an out-of-range id is treated as what it is: an id that cannot match anything, and
therefore the same generic 404 a missing row gets, on both engines, on reads and on
writes. The check is a **route class** rather than a per-parameter annotation so that
no route can be added without it and no handler has to remember it; a per-route
`Path(le=...)` would also answer 422, which would tell an unauthorized caller that the
route exists and its id was merely too large.

A *non-numeric* segment is deliberately left alone: `/projects/abc` is a malformed
request, not a lookup for an object, and FastAPI's 422 for it is unchanged. Only the
legacy `/api/v1` routes outside the `/api/v1/platform` prefix keep their old
behaviour; they are out of this wave's scope.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import HTTPException
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import Response

#: Inclusive range a platform id may occupy: the signed 32-bit `Integer` both engines
#: use for every `id` primary key. Kept here, not imported from `concurrency`, because
#: this guard runs before any delivery code and must not drag the write machinery in.
MIN_PLATFORM_ID = -(2**31)
MAX_PLATFORM_ID = 2**31 - 1


def path_id_in_range(raw: str) -> bool:
    """True when `raw` is not a decimal integer outside the 32-bit column range.

    Non-numeric input is *in range* by this predicate: it is not this guard's business
    and stays FastAPI's 422. `str.isdigit()` alone is not enough — it is True for
    `'²'` and `'١'`, which `int()` then rejects — so the digits are required to be
    ASCII as well.
    """
    digits = raw[1:] if raw[:1] in ("-", "+") else raw
    if not digits or not (digits.isascii() and digits.isdigit()):
        return True
    return MIN_PLATFORM_ID <= int(raw) <= MAX_PLATFORM_ID


class BoundedIdRoute(APIRoute):
    """`route_class` for the platform routers: out-of-range `*_id` → generic 404.

    Runs before the endpoint's dependencies, so an id that cannot name a row never
    reaches a driver bind, a session, or an authorization decision.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def bounded_id_handler(request: Request) -> Response:
            for name, value in request.path_params.items():
                if name.endswith("_id") and not path_id_in_range(str(value)):
                    raise HTTPException(status_code=404, detail="Not found")
            return await handler(request)

        return bounded_id_handler


__all__ = ["BoundedIdRoute", "MAX_PLATFORM_ID", "MIN_PLATFORM_ID", "path_id_in_range"]
