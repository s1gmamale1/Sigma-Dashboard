"""An incremental `multipart/form-data` scanner for exactly one route shape (§5.4).

**No multipart dependency is added.** `python-multipart` is not in `requirements.txt`
and is not installed, so FastAPI's `File`/`Form`/`UploadFile` are unavailable anyway —
and a dependency that parses attacker-controlled framing is the trade §4.2 already
refuses for PDFs. This is stdlib byte handling accepting exactly the three part names
of this one route.

Three properties are the reason it is incremental rather than a buffer-then-parse:

1. **Part headers come before the part body.** The `file` part's own `Content-Type`
   decides which per-type cap applies, and §5.4 step 5 requires that decision — and the
   415 for an unsupported type — to be made *before one byte of its body is consumed*.
2. **The first limit actually observed wins** (§5.4b). An incremental parser cannot
   refuse a request on a total it has not yet received, so there is exactly one check
   that refuses on an unseen size (the declared `Content-Length` gate, which lives in
   the route) and everything after it refuses in arrival order.
3. **A refusal stops the read** (§5.4c). Every refusal propagates out of `feed`, the
   route stops pulling from `request.stream()`, and the response carries
   `Connection: close` so the unread remainder can never be read as the next request
   on that connection. Nothing is drained.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ... import document_storage as storage
from . import limits

#: Part names this route accepts. `title` is create-only; a `title` on the revision
#: route is an unknown field, not a silently ignored one.
FILE_PART = "file"
TEXT_PARTS = ("title", "note")

_CRLF = b"\r\n"
_HEADER_TERMINATOR = b"\r\n\r\n"


@dataclass
class UploadParts:
    """What the scanner yields once the envelope is complete and inside every cap."""

    #: The raw `file` part bytes, before any re-encode. The idempotency fingerprint
    #: hashes exactly these (§5.4 step 6).
    file_bytes: bytes
    #: The part's own declared type, normalized (`Text/Plain; charset=utf-8` →
    #: `text/plain`). Always one of the six of §4.1 — an unsupported one was refused
    #: 415 at the part header.
    media_type: str
    #: The raw `filename` from the part's `Content-Disposition`, unsanitized.
    raw_filename: str
    title: str | None = None
    note: str | None = None
    #: Total request-envelope bytes observed, framing included.
    total_bytes: int = 0
    #: How many part headers were parsed. Read by the ordering tests of row 3b, which
    #: assert the declared-length gate refuses with **zero** part headers seen.
    part_headers_seen: int = 0


def parse_content_type(raw: str | None) -> bytes:
    """The boundary token from a `multipart/form-data` content type, or a 422.

    RFC 2046 allows the boundary to be quoted. Anything that is not multipart, or has
    no boundary, is a malformed envelope — the same `MULTIPART_INVALID` a framing error
    gets, because a client that sent neither cannot be told which it meant.
    """
    value = (raw or "").strip()
    main, _, parameters = value.partition(";")
    if main.strip().lower() != "multipart/form-data":
        raise limits.multipart_invalid(
            [
                limits.multipart_field_error(
                    FILE_PART, "expected a multipart/form-data body", "multipart.content_type"
                )
            ]
        )
    boundary = ""
    for parameter in parameters.split(";"):
        name, _, candidate = parameter.strip().partition("=")
        if name.strip().lower() == "boundary":
            boundary = candidate.strip()
            if len(boundary) >= 2 and boundary[0] == '"' and boundary[-1] == '"':
                boundary = boundary[1:-1]
            break
    # RFC 2046: 1-70 characters, and it has to survive encoding as latin-1 bytes.
    if not boundary or len(boundary) > 70:
        raise limits.multipart_invalid(
            [
                limits.multipart_field_error(
                    FILE_PART, "the multipart boundary is missing or malformed", "multipart.boundary"
                )
            ]
        )
    try:
        return boundary.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise limits.multipart_invalid(
            [
                limits.multipart_field_error(
                    FILE_PART, "the multipart boundary is missing or malformed", "multipart.boundary"
                )
            ]
        ) from exc


def _partial_prefix(buffer: bytearray | bytes, needle: bytes) -> int:
    """Length of the longest suffix of `buffer` that is a **proper** prefix of `needle`.

    The one piece of arithmetic behind both "first observed wins" rules (I1, I2): those
    trailing bytes are the only ones a later byte could still turn into `needle`, so they
    are the only ones that may be withheld from the part's size or from the part-header
    bound. A full match is never considered here — the caller searched for one first and
    would have consumed it.
    """
    limit = min(len(needle) - 1, len(buffer))
    for size in range(limit, 0, -1):
        if buffer[len(buffer) - size :] == needle[:size]:
            return size
    return 0


def _framing_error(message: str) -> Exception:
    return limits.multipart_invalid(
        [limits.multipart_field_error(FILE_PART, message, "multipart.framing")]
    )


@dataclass
class _Part:
    name: str
    filename: str = ""
    media_type: str = ""
    cap: int = 0
    chunks: list[bytes] = field(default_factory=list)
    size: int = 0


class MultipartScanner:
    """Fed chunks, yields nothing and raises the first limit it observes.

    State machine over one buffer: *preamble* (discard until the first delimiter),
    *delimiter* (decide `--` end vs `\\r\\n` next part), *headers* (to the blank
    line), *body* (to `\\r\\n--boundary`). In the body state the buffer withholds
    exactly the **minimal possible delimiter prefix** — the longest trailing run that
    could still turn into `\\r\\n--boundary` — because a body byte emitted early can
    never be taken back, while a byte withheld that is already identifiable as content
    delays the limit it should have been charged against (I1). The part-header bound is
    the same arithmetic (I2): a byte that cannot still be the header terminator is a
    header byte, whether the terminator has arrived or not.
    """

    def __init__(self, boundary: bytes, *, allow_title: bool) -> None:
        self._delimiter = b"--" + boundary
        self._allowed = {FILE_PART, "note"} | ({"title"} if allow_title else set())
        self._buffer = bytearray()
        self._state = "preamble"
        self._seen: set[str] = set()
        self._current: _Part | None = None
        self._file: _Part | None = None
        self._text: dict[str, str] = {}
        self.total_bytes = 0
        self.part_headers_seen = 0
        self.closed = False

    # ---------------------------------------------------------------- feed #

    def feed(self, chunk: bytes) -> None:
        """One chunk from `request.stream()`. Raises on the first limit observed.

        **The envelope ceiling is a byte position, not a per-chunk verdict** (§5.4b, I1).
        Only the bytes that sit at or below `REQUEST_MAX_BYTES` are handed to the parser;
        anything past that offset is never looked at, so a part-level refusal carried by
        a later byte of the same chunk can no longer overtake an envelope overflow the
        client had already committed. The consequence is the property the rule is really
        about: the answer is identical whether the body arrives one byte at a time, in odd
        chunks or in one piece, because `_drain` is a pure function of the byte sequence
        fed to it and this method now feeds the same prefix in every case.

        Everything after the closing delimiter is the RFC 2046 epilogue: still counted
        toward the total, otherwise discarded.
        """
        if not chunk:
            return
        consumable = limits.REQUEST_MAX_BYTES - self.total_bytes
        self.total_bytes += len(chunk)
        accepted = chunk if len(chunk) <= consumable else chunk[: max(consumable, 0)]
        if accepted and not self.closed:
            self._buffer += accepted
            self._drain()
        if self.total_bytes > limits.REQUEST_MAX_BYTES:
            raise limits.request_too_large()

    def finish(self) -> UploadParts:
        """The stream ended. Either the envelope was complete or it is malformed."""
        if not self.closed:
            raise _framing_error("the multipart body ended before its closing boundary")
        if self._file is None:
            raise limits.multipart_invalid(
                [limits.multipart_field_error(FILE_PART, "Field required", "missing")]
            )
        return UploadParts(
            file_bytes=b"".join(self._file.chunks),
            media_type=self._file.media_type,
            raw_filename=self._file.filename,
            title=self._text.get("title"),
            note=self._text.get("note"),
            total_bytes=self.total_bytes,
            part_headers_seen=self.part_headers_seen,
        )

    # --------------------------------------------------------------- states #

    def _drain(self) -> None:
        while True:
            if self._state == "preamble":
                index = self._buffer.find(self._delimiter)
                if index < 0:
                    self._keep_tail(len(self._delimiter))
                    return
                del self._buffer[: index + len(self._delimiter)]
                self._state = "delimiter"
            elif self._state == "delimiter":
                if len(self._buffer) < 2:
                    return
                head = bytes(self._buffer[:2])
                if head == b"--":
                    self.closed = True
                    self._buffer.clear()
                    return
                if head != _CRLF:
                    raise _framing_error("the multipart boundary is malformed")
                del self._buffer[:2]
                self._state = "headers"
            elif self._state == "headers":
                index = self._buffer.find(_HEADER_TERMINATOR)
                if index < 0:
                    # Only the bytes that cannot still *be* the terminator are header
                    # bytes; the rest are withheld exactly as a body's are (I2).
                    pending = len(self._buffer) - _partial_prefix(
                        self._buffer, _HEADER_TERMINATOR
                    )
                    if pending > limits.MAX_PART_HEADER_BYTES:
                        raise _framing_error("a multipart part header is too long")
                    return
                # **The same bound on a complete header** (I2). Checking it only while
                # the terminator was absent meant a header delivered whole bypassed the
                # cap while the identical header split across two reads was refused,
                # which is precisely the chunk-dependence §5.4 forbids.
                if index > limits.MAX_PART_HEADER_BYTES:
                    raise _framing_error("a multipart part header is too long")
                raw = bytes(self._buffer[:index])
                del self._buffer[: index + len(_HEADER_TERMINATOR)]
                self._begin_part(raw)
                self._state = "body"
            elif self._state == "body":
                needle = _CRLF + self._delimiter
                index = self._buffer.find(needle)
                if index < 0:
                    # **Withhold the minimal possible delimiter prefix, never a fixed
                    # tail** (I1). Holding `len(needle)` bytes back unconditionally
                    # delayed the per-type cap by up to that many bytes, which let a
                    # later envelope overflow overtake a part refusal the parser could
                    # already identify — the ordering §5.4b settles the other way. Only
                    # a suffix that could still begin `\r\n--boundary` is unidentifiable;
                    # everything before it is content and is emitted (and therefore
                    # charged) now. The withheld length is a function of the byte
                    # sequence alone, so the answer is the same at every chunk size.
                    keep = _partial_prefix(self._buffer, needle)
                    if len(self._buffer) > keep:
                        emit = len(self._buffer) - keep
                        self._write(bytes(self._buffer[:emit]))
                        del self._buffer[:emit]
                    return
                self._write(bytes(self._buffer[:index]))
                del self._buffer[: index + len(needle)]
                self._end_part()
                self._state = "delimiter"
            else:  # pragma: no cover - the four states above are exhaustive
                raise AssertionError(self._state)

    def _keep_tail(self, keep: int) -> None:
        if len(self._buffer) > keep:
            del self._buffer[: len(self._buffer) - keep]

    # ---------------------------------------------------------------- parts #

    def _begin_part(self, raw_headers: bytes) -> None:
        headers = _parse_headers(raw_headers)
        disposition = headers.get("content-disposition", "")
        name, filename = _parse_disposition(disposition)
        if name is None:
            raise _framing_error("a multipart part has no name")
        if name not in self._allowed:
            raise limits.multipart_invalid(
                [limits.multipart_field_error(name, "Extra inputs are not permitted", "extra_forbidden")]
            )
        if name in self._seen:
            raise limits.multipart_invalid(
                [limits.multipart_field_error(name, "this field was sent more than once", "duplicate")]
            )
        self._seen.add(name)
        self.part_headers_seen += 1
        if name == FILE_PART:
            # §5.4 step 5: the type is settled here, before one body byte, and an
            # unsupported one stops the read at once. `normalize_media_type` returns a
            # normalized string even for a type it does not support, because the
            # fingerprint needs it either way.
            media_type = storage.normalize_media_type(headers.get("content-type", ""))
            if media_type not in storage.DECLARED_MEDIA_TYPES:
                raise limits.type_unsupported()
            self._current = _Part(
                name=name,
                filename=filename or "",
                media_type=media_type,
                cap=storage.MAX_INPUT_BYTES[media_type],
            )
        else:
            # §5.4 step 4: a text part is capped at its own §11 limit **as it streams**,
            # not at generous framing slack that would defer the refusal until the file
            # body had been read too (M1).
            self._current = _Part(name=name, cap=limits.TEXT_PART_BYTE_CAPS[name])

    def _write(self, data: bytes) -> None:
        if not data:
            return
        part = self._current
        if part is None:  # pragma: no cover - `body` is only entered via `_begin_part`
            raise AssertionError("body bytes with no current part")
        part.size += len(data)
        if part.size > part.cap:
            if part.name == FILE_PART:
                # At cap + 1, not at the end of the part: the refusal is about the cap,
                # so it must fire on the byte that crosses it (§5.4 step 5).
                raise limits.document_too_large(part.cap)
            # A text part past its §11 byte bound cannot satisfy the model, so it answers
            # the model's own `VALIDATION_ERROR` rather than a framing code — the refusal
            # must not change identity with the byte it was caught on (M1).
            raise limits.text_part_too_long(part.name)
        part.chunks.append(data)

    def _end_part(self) -> None:
        part = self._current
        if part is None:  # pragma: no cover - as above
            raise AssertionError("part end with no current part")
        self._current = None
        if part.name == FILE_PART:
            self._file = part
            return
        raw = b"".join(part.chunks)
        try:
            self._text[part.name] = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise limits.multipart_invalid(
                [limits.multipart_field_error(part.name, "this field is not valid UTF-8", "not_utf8")]
            ) from exc


def _parse_headers(raw: bytes) -> dict[str, str]:
    """Part headers as a lower-cased mapping. A malformed line is a framing error.

    **Decoded as UTF-8, with latin-1 as the fallback** (I5). RFC 7578 §5.1 is explicit
    that a `filename` in a `multipart/form-data` part is UTF-8, and every browser and
    `curl` sends it that way, so decoding the header bytes as latin-1 turned a benign
    `名.txt` into five mojibake codepoints *before* §4.4 ever saw it — the sanitizer
    cannot undo a decode. A name that is not valid UTF-8 is not a framing error either:
    it falls back to latin-1, which cannot fail, and reaches the sanitizer as the bytes
    it was. Nothing else this function returns is affected, because the only other value
    the route reads from a part header (`Content-Type`) is ASCII by its own grammar.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    headers: dict[str, str] = {}
    for line in text.split(_CRLF.decode("ascii")):
        if not line:
            continue
        name, separator, value = line.partition(":")
        if not separator or not name.strip():
            raise _framing_error("a multipart part header is malformed")
        headers[name.strip().lower()] = value.strip()
    return headers


def _decode_extended(raw: str) -> str | None:
    """RFC 5987/8187 `charset'language'pct-encoded` → text, or `None` if unusable.

    Honoured on `filename*` because RFC 7578 §4.2 names it as the way a client states a
    name's encoding explicitly, and a client that bothered to say so is the one whose
    name we are most able to get right. Only the two charsets the RFC defines are
    accepted; anything else, or a percent escape that does not decode, is ignored in
    favour of the plain `filename`, never raised — a name is not framing.
    """
    charset, _, remainder = raw.partition("'")
    _language, separator, encoded = remainder.partition("'")
    if not separator:
        return None
    label = charset.strip().lower()
    if label not in ("utf-8", "iso-8859-1"):
        return None
    out = bytearray()
    index = 0
    while index < len(encoded):
        character = encoded[index]
        if character == "%":
            digits = encoded[index + 1 : index + 3]
            if len(digits) != 2 or not all(c in "0123456789abcdefABCDEF" for c in digits):
                return None
            out.append(int(digits, 16))
            index += 3
            continue
        out.extend(character.encode("utf-8"))
        index += 1
    try:
        return out.decode("utf-8" if label == "utf-8" else "latin-1")
    except UnicodeDecodeError:
        return None


def _parse_disposition(value: str) -> tuple[str | None, str | None]:
    """`form-data; name="file"; filename="x"` → `("file", "x")`.

    Quoted values may carry a backslash escape; everything else is taken literally. A
    disposition that is not `form-data` names no part of this request.

    `filename*` **wins over** `filename` when it decodes (RFC 7578 §4.2, I5): it is the
    client stating the name's encoding rather than leaving the server to assume one, and
    RFC 8187 requires the extended form to be preferred wherever both are present.
    """
    main, _, parameters = value.partition(";")
    if main.strip().lower() != "form-data":
        return None, None
    found: dict[str, str] = {}
    for parameter in _split_parameters(parameters):
        key, separator, raw = parameter.partition("=")
        if not separator:
            continue
        found[key.strip().lower()] = _unquote(raw.strip())
    extended = found.get("filename*")
    filename = _decode_extended(extended) if extended is not None else None
    return found.get("name"), filename if filename is not None else found.get("filename")


def _split_parameters(raw: str) -> list[str]:
    """Split on `;` outside a quoted string, so `filename="a;b"` stays one parameter."""
    parts: list[str] = []
    current: list[str] = []
    quoted = False
    escaped = False
    for character in raw:
        if escaped:
            current.append(character)
            escaped = False
            continue
        if quoted and character == "\\":
            current.append(character)
            escaped = True
            continue
        if character == '"':
            quoted = not quoted
            current.append(character)
            continue
        if character == ";" and not quoted:
            parts.append("".join(current))
            current = []
            continue
        current.append(character)
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
        out: list[str] = []
        escaped = False
        for character in inner:
            if escaped:
                out.append(character)
                escaped = False
            elif character == "\\":
                escaped = True
            else:
                out.append(character)
        return "".join(out)
    return raw


__all__ = ["FILE_PART", "TEXT_PARTS", "MultipartScanner", "UploadParts", "parse_content_type"]
