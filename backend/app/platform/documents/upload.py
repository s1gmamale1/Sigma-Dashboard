"""Reading one upload body, in the order §5.4 fixes.

The ordering **is** the security property, so it is one function rather than a handful
of checks spread over the route:

* **(a) Declared length, before the body.** A `Content-Length` greater than
  `REQUEST_MAX_BYTES` is 413 `REQUEST_TOO_LARGE` **before one body byte is read**, so no
  part header is ever parsed. This is the only check that refuses on a size the server
  has not seen.
* **(b) While streaming, the first limit actually observed wins** — including for every
  request with no `Content-Length` at all. The parser refuses on whichever of the
  envelope total, a framing error, an unsupported declared type or a per-type cap it
  reaches first, in **arrival order**, not in any fixed code order.
* **(c) A refusal stops the read.** There is no drain and no read-and-discard: the
  refusal propagates out of the `async for`, the iterator is abandoned and the response
  carries `Connection: close`, so the unread remainder can never be read as the next
  request on that connection.

The whole read sits under one total deadline. A per-chunk timeout would not bound it —
an attacker simply sends a byte more often — and the byte caps do not either, because a
client dripping bytes stays under every one of them while holding the request, and its
authorization window, open.
"""

from __future__ import annotations

import asyncio

from fastapi import Request

from . import limits
from .multipart import MultipartScanner, UploadParts, parse_content_type


def _declared_length_gate(request: Request) -> None:
    """(a). Refuses before `request.stream()` is touched, or returns and trusts nothing.

    An absent or dishonest `Content-Length` changes nothing: the scanner's running total
    is the enforcement. Nineteen digits covers every plausible length, and beyond it
    `int()` on untrusted text is both pointless and — past CPython's 4300-digit
    conversion limit — a `ValueError` in the middle of a route.
    """
    declared = request.headers.get("content-length")
    if declared is None:
        return
    candidate = declared.strip()
    if not (candidate.isascii() and candidate.isdigit()):
        return
    if len(candidate) > limits.MAX_LENGTH_DIGITS or int(candidate) > limits.REQUEST_MAX_BYTES:
        raise limits.request_too_large()


async def read_upload(
    request: Request, *, allow_title: bool, deadline_seconds: float | None = None
) -> UploadParts:
    """The `file` part's raw bytes plus `title`/`note`, or the first refusal observed."""
    _declared_length_gate(request)
    boundary = parse_content_type(request.headers.get("content-type"))
    scanner = MultipartScanner(boundary, allow_title=allow_title)

    async def collect() -> UploadParts:
        async for chunk in request.stream():
            scanner.feed(chunk)
        return scanner.finish()

    deadline = (
        limits.UPLOAD_READ_DEADLINE_SECONDS if deadline_seconds is None else deadline_seconds
    )
    try:
        return await asyncio.wait_for(collect(), timeout=deadline)
    except (TimeoutError, asyncio.TimeoutError) as exc:  # noqa: UP041 - aliased on 3.11+
        raise limits.upload_timeout(deadline) from exc


__all__ = ["read_upload"]
