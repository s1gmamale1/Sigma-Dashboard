"""Reading one request body under a bound, in the order §5.4 fixes.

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

**The same three rules govern the lane's two JSON bodies** (the decision and the restore,
§5.5-5.6), which is why `read_bounded_body` lives here beside the multipart reader and
shares its `Content-Length` rule rather than spelling it a second time. Those two used
`await request.body()`, which buffers whatever a client sends before anything is measured
— a 256 MiB body raised RSS by 783 MB in the W6 gate. They have no parts and no framing,
so their whole bound is one running total: a flat 64 KiB memory guard that is about the
transport only and leaves every §11 field rule to run, unchanged, on the parsed body.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import Request

from ..delivery.errors import DeliveryError
from . import limits
from .multipart import MultipartScanner, UploadParts, parse_content_type


def _declared_length_over(request: Request, max_bytes: int) -> bool:
    """(a). Answers from the header alone, before `request.stream()` is touched.

    An absent or dishonest `Content-Length` changes nothing: the running total is the
    enforcement, which is why this only ever *adds* a refusal. Nineteen digits covers
    every plausible length, and beyond it `int()` on untrusted text is both pointless
    and — past CPython's 4300-digit conversion limit — a `ValueError` in the middle of a
    route.
    """
    declared = request.headers.get("content-length")
    if declared is None:
        return False
    candidate = declared.strip()
    if not (candidate.isascii() and candidate.isdigit()):
        return False
    return len(candidate) > limits.MAX_LENGTH_DIGITS or int(candidate) > max_bytes


def _declared_length_gate(request: Request) -> None:
    """The upload envelope's half of (a)."""
    if _declared_length_over(request, limits.REQUEST_MAX_BYTES):
        raise limits.request_too_large()


async def read_bounded_body(
    request: Request, *, max_bytes: int, refuse: Callable[[], DeliveryError]
) -> bytes:
    """The whole body, or `refuse()` on the byte that crosses `max_bytes`.

    The three rules of this module's header, for a body with no parts:

    * the declared length is honoured first and **never trusted alone** — a chunked body
      carries none at all, so the running total below is the real enforcement;
    * the read stops at `max_bytes + 1` bytes (plus at most the tail of the chunk that
      crossed it, which is what an iterator yields), so nothing proportional to what the
      client chose to send is ever held;
    * the refusal propagates out of the `async for`, abandoning the iterator rather than
      draining it, and `refuse()` carries `Connection: close` (§5.4c).

    `refuse` is a callable the caller supplies rather than a code this module picks: the
    refusal belongs to the route's contract, and for these two bodies it is byte for byte
    the one the model answers for an over-long `note`.

    `max_bytes` is a **memory** bound, not a field limit. Nothing here decodes, so nothing
    here can know what encoding the bytes are in or how much of them is whitespace; the
    caller's ceiling has to be generous enough for the worst legal encoding of whatever it
    permits, and the semantic rules run afterwards on the parsed body.
    """
    if _declared_length_over(request, max_bytes):
        raise refuse()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        chunks.append(chunk)
        if total > max_bytes:
            raise refuse()
    return b"".join(chunks)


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


__all__ = ["read_bounded_body", "read_upload"]
