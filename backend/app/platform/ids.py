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

A segment the route would *not* accept as an integer is deliberately left alone:
`/projects/abc` is a malformed request, not a lookup for an object, and FastAPI's 422
for it is unchanged. What counts as an integer is not re-derived here — the guard runs
the same validation the route does and bounds the value that comes out, so every
spelling FastAPI accepts is bounded and every spelling it rejects still 422s. Only the
legacy `/api/v1` routes outside the `/api/v1/platform` prefix keep their old
behaviour; they are out of this wave's scope.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import HTTPException
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request
from starlette.responses import Response

#: Inclusive range a platform id may occupy: the signed 32-bit `Integer` both engines
#: use for every `id` primary key. Kept here, not imported from `concurrency`, because
#: this guard runs before any delivery code and must not drag the write machinery in.
MIN_PLATFORM_ID = -(2**31)
MAX_PLATFORM_ID = 2**31 - 1

#: Inclusive upper bound for a platform `offset` query parameter. Same 32-bit ceiling,
#: and for the same reason: an `offset` reaches the driver as an `OFFSET` bind, and a
#: value past 64 bits is not a number either engine's protocol can carry — psycopg
#: raised and the route answered 500, as the W5 QA gate found, while SQLite answered a
#: different error for the same request. `le=` turns both into the 422 a bad query
#: parameter already gets: this is a *filter* on an already-authorized collection, so
#: unlike an out-of-range path id it does not need the generic 404, and answering an
#: empty page instead would hide the caller's bug. `limit` already carried `le=100`.
MAX_PLATFORM_OFFSET = 2**31 - 1

#: The *same* validation FastAPI applies to a `project_id: int` path parameter, in the
#: same lax mode. Reusing it is the whole point: a hand-written digit check has to
#: re-derive what counts as an integer, and it got that wrong — lax `int` also accepts
#: surrounding whitespace, a leading sign, `_` digit separators and a trailing `.0`, so
#: `" 9223372036854775808 "` sailed past a digits-only guard and reached the driver as
#: a number. Deciding on the value the route would actually parse closes that class by
#: construction rather than one spelling at a time.
_PATH_ID = TypeAdapter(int)


def parsed_path_id(raw: str) -> int | None:
    """The integer this path segment would be validated into, or `None` if it would not.

    **Never raises.** A decimal past CPython's int/str conversion limit (4300 digits by
    default) makes a bare `int(raw)` raise `ValueError` — which, from inside a route
    handler wrapper, is exactly the 500 this module exists to prevent. Pydantic reports
    the same input as a `ValidationError`, so it comes back as `None` here and stays the
    422 that FastAPI's own validation was always going to give it.
    """
    try:
        return _PATH_ID.validate_python(raw)
    except ValidationError:
        return None


def path_id_in_range(raw: str) -> bool:
    """True unless `raw` parses to an integer outside the 32-bit column range.

    Input the route would not accept as an integer is *in range* by this predicate: it
    is not this guard's business and stays FastAPI's 422.
    """
    value = parsed_path_id(raw)
    return value is None or MIN_PLATFORM_ID <= value <= MAX_PLATFORM_ID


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


__all__ = [
    "BoundedIdRoute",
    "MAX_PLATFORM_ID",
    "MAX_PLATFORM_OFFSET",
    "MIN_PLATFORM_ID",
    "parsed_path_id",
    "path_id_in_range",
]
