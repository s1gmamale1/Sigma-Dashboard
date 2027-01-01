"""The single deterministic list of W6 test row 5's document fixtures.

Row 5 of ``docs/plans/w6-documents-tests.md`` is **23 fixture cases over 22
files** — the polyglot is driven under two declared types — and §12.1 says that
list is not repeated anywhere: the unit tests
(``backend/tests/test_document_storage.py``) and the E2E seed both read it from
here, so "fixture → declared type → expected status/code/reason" has one
address.

Everything is generated in code and everything is synthetic, for the reason
``test_w5_icons.py`` states for the icon fixtures: a validator's whole job is to
be fed hostile bytes, and bytes written by the test are bytes whose *exact*
shape — a lying header, a malformed escape, a stream that inflates past a bound
— the assertions can depend on. There is not one binary file in the repository
and nothing here reads one.

Two notes on arithmetic the row's wording glosses:

* The "**17 MP PNG**" case is built at **4096 x 4096 = 16 777 216 px**. 17 MP is
  not reachable inside ``MAX_SOURCE_SIDE`` at all (4096 x 4096 is 16.78 MP), and
  the point of the case is the *pixel* bound rather than the side bound, so this
  is the largest image that passes the per-side check and fails
  ``MAX_SOURCE_PIXELS = 16 000 000``. The decode-bomb case covers the side bound.
* The **photographic JPEG** whose PNG re-encode exceeds 20 MiB is a real
  3000 x 3000 deterministic-noise image: ~4.8 MiB as JPEG (inside the 10 MiB
  input cap) and ~25.8 MiB as PNG. It is the only expensive fixture here, so it
  is cached for the life of the process.
"""

from __future__ import annotations

import functools
import io
import os
import random
import struct
import zipfile
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from PIL import Image

from backend.app import document_storage as storage

#: Deterministic pixel and byte noise. A fixed seed is the whole point: the
#: photographic JPEG below has to be the same bytes on every run, or its
#: "re-encodes past 20 MiB" assertion is a coin flip.
NOISE_SEED = 20261229

TEXT_CAP = storage.MAX_INPUT_BYTES["text/plain"]
IMAGE_CAP = storage.MAX_INPUT_BYTES["image/png"]
PDF_CAP = storage.MAX_INPUT_BYTES["application/pdf"]


# --------------------------------------------------------------------------- #
# Builders.
# --------------------------------------------------------------------------- #


def _image(size: tuple[int, int]) -> Image.Image:
    """A non-uniform image, so a resize or a re-encode is visible in the pixels."""
    image = Image.new("RGB", size)
    width, height = size
    for x in range(width):
        for y in range(height):
            image.putpixel((x, y), (x * 7 % 256, y * 11 % 256, (x + y) % 256))
    return image


def _encode(image: Image.Image, fmt: str, **kwargs: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def png(size: tuple[int, int] = (120, 80)) -> bytes:
    return _encode(_image(size), "PNG")


def jpeg(size: tuple[int, int] = (120, 80)) -> bytes:
    return _encode(_image(size), "JPEG")


def webp(size: tuple[int, int] = (120, 80)) -> bytes:
    return _encode(_image(size), "WEBP", lossless=True)


def animated_webp() -> bytes:
    """A three-frame animated WebP.

    The frames must *differ*: the encoder drops a frame identical to the one
    before it, which would quietly leave a one-frame file and a test that
    passes for no reason.
    """
    frames = [Image.new("RGB", (32, 32), (shade * 80, 10, 10)) for shade in range(1, 4)]
    return _encode(
        frames[0], "WEBP", save_all=True, append_images=frames[1:], duration=100, loop=0
    )


def png_claiming_size(width: int, height: int) -> bytes:
    """A real 8x8 PNG whose IHDR *claims* to be ``width`` x ``height``.

    How the "huge dimensions" cases stay cheap and, more importantly, honest:
    the pipeline promises to decide on the header before it allocates a pixel
    buffer, so the fixture is a header that would be ruinous to believe over a
    body that is 8x8. Rewriting IHDR means recomputing its CRC — Pillow checks
    it, and a fixture rejected for a bad checksum would prove nothing.
    """
    raw = png((8, 8))
    depth, colour, compression, filtering, interlace = struct.unpack(">BBBBB", raw[24:29])
    payload = struct.pack(
        ">IIBBBBB", width, height, depth, colour, compression, filtering, interlace
    )
    crc = zlib.crc32(b"IHDR" + payload) & 0xFFFFFFFF
    return raw[:16] + payload + struct.pack(">I", crc) + raw[33:]


@functools.cache
def photographic_jpeg() -> bytes:
    """A JPEG inside the 10 MiB input cap whose PNG re-encode exceeds 20 MiB.

    Deterministic noise is the trick: a photographic image compresses well as
    JPEG and badly as PNG, and noise is the extreme of that. 3000 x 3000 at
    quality 30 with no chroma subsampling measures ~4.8 MiB as JPEG and
    ~25.8 MiB as the PNG `normalize_icon` would store, a ~23 % margin over
    `MAX_STORED_BYTES`. Cached: building it measures ~0.25 s and ~80 MiB of
    transient buffers, and validating it a further ~1.5 s, which is worth paying
    once per process rather than once per test.
    """
    side = 3000
    pixels = random.Random(NOISE_SEED).randbytes(side * side * 3)
    image = Image.frombytes("RGB", (side, side), pixels)
    return _encode(image, "JPEG", quality=30, subsampling=0)


def polyglot_png_zip() -> bytes:
    """A valid PNG carrying a valid ZIP central directory after its IEND.

    Driven twice: as `image/png` it is accepted and the re-encode from raw
    pixel data drops the trailer by construction, and as `application/pdf` it
    is a `TYPE_MISMATCH` — the declared type chose the validator and the bytes
    carry another family's magic.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "synthetic polyglot payload")
    return png((120, 80)) + buffer.getvalue()


def pdf_document(body: bytes = b"", *, header: bytes = b"%PDF-1.5", eof: bool = True) -> bytes:
    """A minimal PDF shell around `body`."""
    parts = [header, b"\n", body, b"\ntrailer\n<</Size 2>>\nstartxref\n9\n"]
    if eof:
        parts.append(b"%%EOF\n")
    return b"".join(parts)


def pdf_stream_object(number: int, dictionary: bytes, body: bytes) -> bytes:
    """One indirect object carrying a stream with `dictionary` in front of it."""
    return b"%d 0 obj\n<<%s>>\nstream\n%s\nendstream\nendobj" % (number, dictionary, body)


def _flate(payload: bytes) -> bytes:
    return zlib.compress(payload, 9)


def pdf_with_javascript() -> bytes:
    return pdf_document(b"1 0 obj\n<</Type/Action/S/JavaScript/JS(synthetic)>>\nendobj")


def pdf_with_launch() -> bytes:
    return pdf_document(b"1 0 obj\n<</Type/Action/S/Launch/F(synthetic)>>\nendobj")


def pdf_with_hex_escaped_javascript() -> bytes:
    """`/J#61vaScript` — the same class, written so a naive matcher misses it."""
    return pdf_document(b"1 0 obj\n<</Type/Action/S/J#61vaScript>>\nendobj")


def pdf_encrypted() -> bytes:
    """`/Encrypt` in the trailer: refused first, because nothing else can be read."""
    return (
        b"%PDF-1.5\n"
        b"1 0 obj\n<</Filter/Standard/V 2/R 3/Length 128>>\nendobj\n"
        b"trailer\n<</Size 2/Encrypt 1 0 R>>\nstartxref\n9\n%%EOF\n"
    )


def pdf_truncated() -> bytes:
    """A real PDF cut off mid-object: no trailer, no `%%EOF`."""
    whole = pdf_document(b"1 0 obj\n<</Type/Catalog/Pages 2 0 R>>\nendobj")
    return whole[: len(whole) // 2]


def pdf_without_eof_marker() -> bytes:
    """Structurally complete, `%%EOF` deliberately absent."""
    return pdf_document(b"1 0 obj\n<</Type/Catalog>>\nendobj", eof=False)


def pdf_objstm_active_content() -> bytes:
    """Active content hidden inside a FlateDecode `/ObjStm`.

    Proves §4.2 step 4: the scan runs over the *decoded* bytes, so compressing
    `/JavaScript` into an object stream does not hide it.
    """
    return pdf_document(
        pdf_stream_object(
            1,
            b"/Type/ObjStm/N 1/First 6/Filter/FlateDecode",
            _flate(b"2 0 <</Type/Action/S/JavaScript>>"),
        )
    )


def pdf_objstm_not_flate() -> bytes:
    """An `/ObjStm` this gate cannot inflate: refused rather than skipped."""
    return pdf_document(
        pdf_stream_object(1, b"/Type/ObjStm/N 1/First 6/Filter/LZWDecode", b"synthetic-opaque")
    )


def pdf_inflate_bomb() -> bytes:
    """A few KiB inflating to 4 MiB — far past the 100:1 per-stream ratio."""
    return pdf_document(
        pdf_stream_object(1, b"/Filter/FlateDecode", _flate(b"\x00" * (4 << 20)))
    )


#: `/` and `#` are the two bytes that make random ballast mean anything at all to
#: the name scan: `/` starts a name token and `#` inside one may be an escape.
#: Mapping both to `_` leaves ballast that cannot produce a name token in the
#: first place, so a bound measured against it is measured against the bound and
#: nothing else — and it costs the ballast nothing, since it is still 7.9 bits a
#: byte and still incompressible, the only property it is there for.
_BALLAST_SAFE = bytes.maketrans(b"/#", b"__")


def flate_ballast(length: int, *, seed: int = NOISE_SEED) -> bytes:
    """`length` bytes deflate cannot shrink and the PDF name scan cannot read."""
    return random.Random(seed).randbytes(length).translate(_BALLAST_SAFE)


def byte_noise(length: int, *, seed: int = NOISE_SEED) -> bytes:
    """`length` bytes of untranslated noise, `/` and `#` included.

    The deliberate opposite of :func:`flate_ballast`: ballast is kept clear of
    the name scan so that a bound can be measured without it, while this is for
    the cases that want the scan to meet real binary rubbish — names that are
    not names and `#` escapes that do not decode.
    """
    return random.Random(seed).randbytes(length)


def flate_stored_stream(length: int) -> bytes:
    """A zlib stream of `length` bytes of ``A`` written as **stored** blocks.

    Level 0 never compresses, so the body is the payload verbatim behind a
    5-byte block header every 64 KiB: a stream whose every raw byte is known and
    name-free, inflating about 1:1. The way to build a *large* stream body that
    is large in the raw file as well, without a kilobyte of high-entropy
    compressed output in it (see :func:`name_clean`).
    """
    return zlib.compress(b"A" * length, 0)


def name_clean(data: bytes) -> bool:
    """True when `data` holds no name token the §4.2 scan has anything to say about.

    §4.2 step 2 reads the **raw file**, stream bodies included, so a fixture
    built to measure a *bound* has to keep its own ballast clear of the name
    scan, or it could be refused for its content before the bound under test is
    ever reached. A malformed `#` escape is no longer one of those ways — it is a
    literal name — but an accidental `/AA` or `/JS` in a kilobyte of deflate
    output still is, which is what the seed search below searches against.
    """
    found = storage._NameFindings()
    storage._scan_names(data, found)
    return not (found.active_name or found.encrypted)


#: How many seeds :func:`pdf_ratio_safe_stream` may try. Roughly one in five
#: lands a body with no accidental name in it, so this is a wide margin; the
#: bound is here so a change in zlib's output fails loudly rather than silently
#: searching forever.
_BALLAST_SEEDS = 40


def pdf_ratio_safe_stream(inflated_bytes: int, ratio: int) -> bytes:
    """One FlateDecode stream body inflating to `inflated_bytes` inside `ratio`:1.

    Used by the row 5c "60 x 1 MiB streams, each under 100:1" case. The ratio's
    denominator is **the bytes zlib actually consumes**, so the ballast that
    holds the ratio down has to sit *inside* the deflate stream rather than
    after it: incompressible noise cannot be compressed below its own length, so
    a payload of ``inflated_bytes // ratio`` noise bytes plus a run of ``A``
    inflates to exactly `inflated_bytes` and can never consume fewer than
    ``inflated_bytes / ratio`` bytes. Padding after the stream would not work —
    :func:`flate_stream_at_exact_ratio` exists for the boundary itself.

    The seed is searched rather than fixed, for the reason :func:`name_clean`
    gives: a body of this size is a kilobyte or more of compressed noise, and a
    fixture that trips `PDF_MALFORMED` on its own bytes measures nothing. The
    search is deterministic — the lowest seed that works, every run.
    """
    ballast = -(-inflated_bytes // ratio)  # ceil: the denominator's floor
    run = max(0, inflated_bytes - ballast)
    for attempt in range(_BALLAST_SEEDS):
        payload = b"A" * run + flate_ballast(inflated_bytes - run, seed=NOISE_SEED + attempt)
        assert len(payload) == inflated_bytes
        body = _flate(payload)
        if name_clean(body) and name_clean(payload):
            return body
    raise AssertionError(f"no clean {ratio}:1 ballast for {inflated_bytes} bytes")


#: How far :func:`flate_stream_at_exact_ratio` may step before it gives up. The
#: search moves one inflated byte at a time once it is near the crossing, and
#: the compressed length only ever jumps by one byte at a time against it, so a
#: few hundred steps is already generous; the bound exists so a pathological
#: encoder change fails loudly instead of spinning.
_RATIO_SEARCH_STEPS = 5000


def flate_stream_at_exact_ratio(ratio: int, *, seed: int = NOISE_SEED) -> tuple[bytes, int]:
    """``(body, inflated)`` where ``inflated == ratio * len(body)`` exactly.

    The exact boundary of the per-stream ratio, built against the denominator
    the scan actually uses: the bytes zlib consumes. Incompressible noise fixes
    the compressed length and a run of ``A`` tunes the inflated length one byte
    at a time, so the crossing can be hit on the nose rather than approached.
    """
    noise = flate_ballast(1024, seed=seed)

    def difference(run: int) -> tuple[int, bytes, int]:
        payload = b"A" * run + noise
        body = _flate(payload)
        return len(payload) - ratio * len(body), body, len(payload)

    low, high = 0, 1 << 21
    while high - low > 4:  # bisect to the neighbourhood of the crossing
        middle = (low + high) // 2
        if difference(middle)[0] < 0:
            low = middle
        else:
            high = middle
    for step in range(_RATIO_SEARCH_STEPS):
        gap, body, inflated = difference(low + step)
        if gap == 0 and name_clean(body):
            return body, inflated
    raise AssertionError(f"no exact {ratio}:1 stream found")


def invalid_utf8_text() -> bytes:
    """A lone continuation byte: valid as bytes, not as UTF-8."""
    return b"synthetic text\n\xff\xfe not utf-8\n"


def text_with_nul() -> bytes:
    return b"synthetic text\n\x00 embedded nul\n"


def pdf_magic_declared_as_text() -> bytes:
    """Real PDF bytes sent as `text/plain`: the magic says another family."""
    return pdf_document(b"1 0 obj\n<</Type/Catalog>>\nendobj")


def oversized_text() -> bytes:
    return b"s" * (TEXT_CAP + 1)


def oversized_png() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * (IMAGE_CAP + 1 - 8)


def oversized_pdf() -> bytes:
    head = b"%PDF-1.5\n"
    tail = b"\n%%EOF\n"
    return head + b"s" * (PDF_CAP + 1 - len(head) - len(tail)) + tail


def empty_file() -> bytes:
    return b""


# --------------------------------------------------------------------------- #
# The list.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class DocumentCase:
    """One row-5 case: a file, the type it is declared as, and the exact answer.

    `code` is the §11 `error.code` and `reason` is `details.reason`, which exists
    only for the 422 `DOCUMENT_REJECTED` rows. :attr:`rejection_code` is what
    `validate_upload` actually raises, because `DocumentRejected` is this
    module's only exception mechanism: the reason for a 422, the error code
    itself for the three non-422 outcomes.
    """

    name: str
    build: Callable[[], bytes]
    declared_type: str
    status: int
    code: str | None = None
    reason: str | None = None
    details: Mapping[str, int | str] = field(default_factory=dict)
    stored_content_type: str | None = None
    stored_filename: str | None = None

    @property
    def rejection_code(self) -> str | None:
        return self.reason or self.code


IMAGE_PIXEL_DETAILS: dict[str, int] = {"max_side": 4096, "max_pixels": 16_000_000}
INFLATE_DETAILS: dict[str, int] = {
    "max_inflated_bytes": storage.PDF_MAX_INFLATED_BYTES,
    "max_inflate_ratio": storage.PDF_MAX_INFLATE_RATIO,
}

#: Row 5, in order. 23 cases over 22 files.
CASES: tuple[DocumentCase, ...] = (
    DocumentCase(
        "empty.txt", empty_file, "text/plain",
        422, "DOCUMENT_REJECTED", "EMPTY_FILE", {"min_bytes": 1},
    ),
    DocumentCase(
        "text-over-cap.txt", oversized_text, "text/plain",
        413, "DOCUMENT_TOO_LARGE", None, {"max_bytes": TEXT_CAP},
    ),
    DocumentCase(
        "image-over-cap.png", oversized_png, "image/png",
        413, "DOCUMENT_TOO_LARGE", None, {"max_bytes": IMAGE_CAP},
    ),
    DocumentCase(
        "pdf-over-cap.pdf", oversized_pdf, "application/pdf",
        413, "DOCUMENT_TOO_LARGE", None, {"max_bytes": PDF_CAP},
    ),
    DocumentCase(
        "invalid-utf8.txt", invalid_utf8_text, "text/plain",
        422, "DOCUMENT_REJECTED", "TEXT_NOT_UTF8", {},
    ),
    DocumentCase(
        "contains-nul.txt", text_with_nul, "text/plain",
        422, "DOCUMENT_REJECTED", "TEXT_CONTAINS_NUL", {},
    ),
    DocumentCase(
        "pdf-declared-as-text.txt", pdf_magic_declared_as_text, "text/plain",
        422, "DOCUMENT_REJECTED", "TYPE_MISMATCH", {},
    ),
    DocumentCase(
        "truncated.pdf", pdf_truncated, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_MALFORMED", {},
    ),
    DocumentCase(
        "no-eof-marker.pdf", pdf_without_eof_marker, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_MALFORMED", {},
    ),
    DocumentCase(
        "javascript-action.pdf", pdf_with_javascript, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_ACTIVE_CONTENT", {"found": "JavaScript"},
    ),
    DocumentCase(
        "launch-action.pdf", pdf_with_launch, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_ACTIVE_CONTENT", {"found": "Launch"},
    ),
    DocumentCase(
        "encrypted.pdf", pdf_encrypted, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_ENCRYPTED", {},
    ),
    DocumentCase(
        # The side bound: a 300-byte header claiming 30000 x 30000.
        "decode-bomb.png", lambda: png_claiming_size(30_000, 30_000), "image/png",
        422, "DOCUMENT_REJECTED", "IMAGE_TOO_MANY_PIXELS", IMAGE_PIXEL_DETAILS,
    ),
    DocumentCase(
        # The pixel bound: 4096 x 4096 = 16 777 216 px, inside 4096 per side.
        "over-pixel-cap.png", lambda: png_claiming_size(4096, 4096), "image/png",
        422, "DOCUMENT_REJECTED", "IMAGE_TOO_MANY_PIXELS", IMAGE_PIXEL_DETAILS,
    ),
    DocumentCase(
        "animated.webp", animated_webp, "image/webp",
        422, "DOCUMENT_REJECTED", "IMAGE_ANIMATED", {"max_frames": 1},
    ),
    DocumentCase(
        "polyglot-png-zip.png", polyglot_png_zip, "image/png",
        201, None, None, {}, "image/png", "polyglot-png-zip.png",
    ),
    DocumentCase(
        "polyglot-png-zip.png", polyglot_png_zip, "application/pdf",
        422, "DOCUMENT_REJECTED", "TYPE_MISMATCH", {},
    ),
    DocumentCase(
        "photographic.jpg", photographic_jpeg, "image/jpeg",
        413, "DOCUMENT_REENCODE_TOO_LARGE", None, {"max_bytes": storage.MAX_STORED_BYTES},
    ),
    DocumentCase(
        "single-frame.webp", webp, "image/webp",
        201, None, None, {}, "image/png", "single-frame.png",
    ),
    DocumentCase(
        "hex-escaped-name.pdf", pdf_with_hex_escaped_javascript, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_ACTIVE_CONTENT", {"found": "JavaScript"},
    ),
    DocumentCase(
        "objstm-active-content.pdf", pdf_objstm_active_content, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_ACTIVE_CONTENT", {"found": "JavaScript"},
    ),
    DocumentCase(
        "objstm-not-flate.pdf", pdf_objstm_not_flate, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_UNINSPECTABLE", INFLATE_DETAILS,
    ),
    DocumentCase(
        "inflate-bomb.pdf", pdf_inflate_bomb, "application/pdf",
        422, "DOCUMENT_REJECTED", "PDF_UNINSPECTABLE", INFLATE_DETAILS,
    ),
)

#: The distinct files behind :data:`CASES`, in first-appearance order.
FILES: tuple[tuple[str, Callable[[], bytes]], ...] = tuple(
    {case.name: case.build for case in CASES}.items()
)


def write_fixture_files(directory: str | os.PathLike[str]) -> dict[str, str]:
    """Write every file of :data:`FILES` into `directory`; return ``{name: path}``.

    The directory is the caller's — a pytest ``tmp_path``, an E2E scratch
    directory — because nothing in this repository may name a host-local path.
    Roughly 32 MiB lands on disk, almost all of it the three over-cap cases.
    """
    written: dict[str, str] = {}
    for name, build in FILES:
        path = os.path.join(os.fspath(directory), name)
        with open(path, "wb") as handle:
            handle.write(build())
        written[name] = path
    return written
