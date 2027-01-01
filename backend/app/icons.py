"""W5 project icons: validation, normalization and storage.

The threat model is "an authenticated user uploads an arbitrary byte string".
Everything here is shaped by three rules:

1. **Cheap checks before expensive ones.** Size and format are decided from the
   bytes themselves, and the pixel dimensions from the image *header*, before a
   single row of pixels is decoded. A 300-byte header can claim 60000x60000.
2. **Nothing of the input survives into the output.** The accepted image is
   re-encoded as a PNG built from raw pixel data, so EXIF, ICC profiles, text
   chunks, and any bytes appended after the image's own end-of-stream marker are
   gone by construction rather than by a strip list.
3. **No decoder text ever reaches the caller.** Pillow's messages quote file
   internals and plugin paths; every failure maps to a fixed message under one
   of the contract's codes. The code is the API, the message is for logs.

The module touches no network and no filesystem: `Image.open` is only ever
handed an in-memory buffer, and nothing here opens a path.

Storage mirrors the rest of the platform: every function operates inside the
caller's transaction and flushes, never commits. The route layer owns
authorization, the byte cap on the request body, `If-Match`, the project write
lock, idempotency and the audit row.
"""
from __future__ import annotations

import hashlib
import io
import struct
import zlib
from dataclasses import dataclass

from PIL import Image, ImageMath, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import DeliveryProjectIcon

#: Hard cap on the upload, checked before anything is decoded. The route caps
#: the request body at the same number; this is the backstop for every other
#: caller.
MAX_INPUT_BYTES = 2 * 1024 * 1024

#: Bounds on the *source* image, read from its header. The megapixel cap is the
#: one that matters: 4096x4096 is 16.7M pixels, so a long thin image can pass
#: the per-side check and still be a decode bomb.
MAX_SOURCE_SIDE = 4096
MAX_SOURCE_PIXELS = 16_000_000

#: The output fit box. Smaller inputs are stored at their own size — the
#: pipeline never upscales, which would invent pixels and inflate the row.
TARGET_SIDE = 256

OUTPUT_CONTENT_TYPE = "image/png"

#: The only Pillow plugins `Image.open` is allowed to consider. Passing this as
#: `formats=` is what keeps the other ~50 bundled decoders — including the ones
#: that read paths out of the file — off the attack surface entirely.
ALLOWED_FORMATS = ("PNG", "JPEG", "WEBP")

#: Magic-byte prefixes, as (offset, bytes, Pillow format name). Sniffing here
#: rather than trusting a declared Content-Type means the format the decoder is
#: told to expect comes from the payload, and `Image.format` is then compared
#: back against it so a PNG header on a JPEG body is a rejection, not a guess.
_MAGIC: tuple[tuple[int, bytes, str], ...] = (
    (0, b"\x89PNG\r\n\x1a\n", "PNG"),
    (0, b"\xff\xd8\xff", "JPEG"),
    (8, b"WEBP", "WEBP"),  # RIFF<4-byte size>WEBP
)

#: Every byte needed to recognise any allowed format.
_MAGIC_WINDOW = max(offset + len(prefix) for offset, prefix, _ in _MAGIC)

#: One fixed message per contract code. Fixed on purpose: a message assembled
#: from a decoder exception, a filename or a dimension is an information channel
#: out of the validator, and these strings are rendered to end users.
_MESSAGES: dict[str, str] = {
    "ICON_EMPTY": "The icon upload is empty.",
    "ICON_TOO_LARGE": "The icon upload is larger than the 2 MiB limit.",
    "ICON_UNSUPPORTED_FORMAT": "The icon must be a PNG, JPEG or WebP image.",
    "ICON_INVALID_IMAGE": "The icon could not be read as a valid image.",
    "ICON_DIMENSIONS_EXCEEDED": "The icon image is too large in pixel dimensions.",
    "ICON_ANIMATED": "The icon must be a single still image, not an animation.",
}

#: Messages for codes that only an **opt-in** caller can reach, kept out of
#: `_MESSAGES` on purpose. `test_w5_icons.py` asserts that every key of
#: `_MESSAGES` is exercised by a `normalize_icon(raw)` call taking the defaults;
#: `ICON_OUTPUT_TOO_LARGE` fires only when a caller passes `max_output_bytes`, so
#: it is unreachable with the defaults and would make that assertion impossible
#: to satisfy. Splitting the mapping keeps the icon contract exactly as it was
#: and still gives the new code a fixed message rather than the fallback.
_OPT_IN_MESSAGES: dict[str, str] = {
    "ICON_OUTPUT_TOO_LARGE": "The re-encoded image is larger than the requested output limit.",
}

#: Fallback for a code this module does not know, so a future caller cannot turn
#: a typo into a `KeyError` traceback.
_FALLBACK_MESSAGE = _MESSAGES["ICON_INVALID_IMAGE"]


class IconRejected(Exception):
    """An upload was refused. `code` is the contract code; the message is fixed.

    Never carries decoder output, the payload, or any measurement of it.
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(_MESSAGES.get(code) or _OPT_IN_MESSAGES.get(code) or _FALLBACK_MESSAGE)


@dataclass(frozen=True)
class NormalizedIcon:
    """The storable result: a PNG nobody but this module produced."""

    data: bytes
    content_type: str
    sha256: str
    width: int
    height: int


def _sniff_format(raw: bytes) -> str:
    """The allowed Pillow format name `raw` begins with, or reject."""
    for offset, prefix, name in _MAGIC:
        if raw[offset : offset + len(prefix)] == prefix:
            return name
    raise IconRejected("ICON_UNSUPPORTED_FORMAT")


def _check_header_dimensions(size: tuple[int, int]) -> None:
    """Bound the source image from its header, before any pixels are read."""
    width, height = size
    if width < 1 or height < 1:
        raise IconRejected("ICON_INVALID_IMAGE")
    if width > MAX_SOURCE_SIDE or height > MAX_SOURCE_SIDE:
        raise IconRejected("ICON_DIMENSIONS_EXCEEDED")
    if width * height > MAX_SOURCE_PIXELS:
        raise IconRejected("ICON_DIMENSIONS_EXCEEDED")


#: Largest PNG chunk payload the walk will consider. The spec caps a chunk length
#: at 2**31-1; anything above that is a corrupt length field, not a big chunk.
_MAX_PNG_CHUNK = 0x7FFFFFFF

#: Critical (uppercase-first) chunk types the spec defines. A critical chunk a
#: decoder does not know must not be decoded at all, so an unknown one is a
#: rejection rather than something to skip.
_PNG_CRITICAL = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND"})

#: Bit depths the spec allows per colour type. Any other pair is a corrupt IHDR,
#: whatever Pillow's own plugin makes of it.
_PNG_BIT_DEPTHS: dict[int, frozenset[int]] = {
    0: frozenset({1, 2, 4, 8, 16}),  # greyscale
    2: frozenset({8, 16}),  # truecolour
    3: frozenset({1, 2, 4, 8}),  # indexed
    4: frozenset({8, 16}),  # greyscale + alpha
    6: frozenset({8, 16}),  # truecolour + alpha
}

#: Channel count per colour type, used to bound the decompressed IDAT stream.
_PNG_CHANNELS: dict[int, int] = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}

#: One scanline's filter byte, plus a little slack, over the bound below.
_PNG_INFLATE_SLACK = 1024


def _parse_png_ihdr(payload: bytes) -> tuple[int, int, int, int]:
    """`(width, height, bit_depth, colour_type)` from a validated IHDR payload.

    Every field is range-checked here, because a decoder handed an IHDR it
    disagrees with is a decoder running on structure nobody validated.
    """
    if len(payload) != 13:
        raise IconRejected("ICON_INVALID_IMAGE")
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", payload
    )
    if width < 1 or height < 1 or width > _MAX_PNG_CHUNK or height > _MAX_PNG_CHUNK:
        raise IconRejected("ICON_INVALID_IMAGE")
    if depth not in _PNG_BIT_DEPTHS.get(colour, frozenset()):
        raise IconRejected("ICON_INVALID_IMAGE")
    # The spec defines exactly one value for each of these three.
    if compression != 0 or filtering != 0 or interlace not in (0, 1):
        raise IconRejected("ICON_INVALID_IMAGE")
    return width, height, depth, colour


def _check_png_idat(stream: bytes, width: int, height: int, depth: int, colour: int) -> None:
    """Inflate the concatenated IDAT payloads far enough to prove they end cleanly.

    Pillow accepts an IDAT stream whose zlib trailer is missing or truncated — it
    has enough pixels by then and never asks whether the stream finished. The
    decompression is bounded by the size the *validated* IHDR implies, so a zip
    bomb inflates to one image's worth of bytes and no further.
    """
    row = (width * _PNG_CHANNELS[colour] * depth + 7) // 8 + 1  # +1 filter byte
    # Interlacing splits the image into seven passes, each carrying its own filter
    # bytes and row padding, so twice the progressive size covers both layouts.
    limit = 2 * row * height + _PNG_INFLATE_SLACK
    decompressor = zlib.decompressobj()
    pending = stream
    produced = 0
    try:
        while pending and not decompressor.eof:
            room = limit - produced
            if room <= 0:  # More pixel data than the validated header can hold.
                raise IconRejected("ICON_INVALID_IMAGE")
            produced += len(decompressor.decompress(pending, min(65536, room)))
            # `max_length` leaves the rest here; feeding `pending` on would drop it.
            pending = decompressor.unconsumed_tail
    except zlib.error:
        raise IconRejected("ICON_INVALID_IMAGE") from None
    if not decompressor.eof:  # Truncated stream, or a missing adler32 trailer.
        raise IconRejected("ICON_INVALID_IMAGE")


def _validate_png_chunks(raw: bytes) -> None:
    """Walk a PNG's chunk stream and reject corruption before any decoding.

    Pillow is lenient where the contract is not: a wrong IDAT CRC, a stream that
    stops before IEND, a nonempty IEND, a second IHDR, an IHDR whose fields do not
    describe any image, an unknown critical chunk, and an IDAT zlib stream with no
    clean end all decode "successfully" enough that re-encoding produces a valid
    output image. Everything here reads lengths, chunk names and CRC32s; the only
    inflate is the bounded IDAT check, and it runs on a header this function has
    already validated.

    Bytes *after* a complete IEND are deliberately tolerated: the re-encode drops
    them, and that behaviour already has its own tests.
    """
    offset = 8  # Past the signature, which `_sniff_format` already matched.
    header: tuple[int, int, int, int] | None = None
    idat = bytearray()
    while offset + 8 <= len(raw):
        (length,) = struct.unpack(">I", raw[offset : offset + 4])
        chunk_type = raw[offset + 4 : offset + 8]
        if length > _MAX_PNG_CHUNK or not chunk_type.isalpha():
            raise IconRejected("ICON_INVALID_IMAGE")
        end = offset + 8 + length
        if end + 4 > len(raw):  # Truncated payload or a missing CRC.
            raise IconRejected("ICON_INVALID_IMAGE")
        (stored_crc,) = struct.unpack(">I", raw[end : end + 4])
        if zlib.crc32(raw[offset + 4 : end]) & 0xFFFFFFFF != stored_crc:
            raise IconRejected("ICON_INVALID_IMAGE")
        payload = raw[offset + 8 : end]
        if chunk_type == b"IHDR":
            if header is not None or offset != 8:  # Duplicate, or not first.
                raise IconRejected("ICON_INVALID_IMAGE")
            header = _parse_png_ihdr(payload)
            # Before any inflate: the pixel bound decides on the header alone.
            _check_header_dimensions((header[0], header[1]))
        elif header is None:  # Any chunk ahead of IHDR.
            raise IconRejected("ICON_INVALID_IMAGE")
        elif chunk_type == b"IDAT":
            idat += payload
        elif chunk_type == b"IEND":
            if length:  # IEND is defined as empty.
                raise IconRejected("ICON_INVALID_IMAGE")
            if not idat:
                raise IconRejected("ICON_INVALID_IMAGE")
            _check_png_idat(bytes(idat), *header)
            return
        elif chunk_type[0:1].isupper() and chunk_type not in _PNG_CRITICAL:
            # A critical chunk this decoder does not define: refuse rather than skip.
            raise IconRejected("ICON_INVALID_IMAGE")
        offset = end + 4
    raise IconRejected("ICON_INVALID_IMAGE")  # Ran out of bytes before IEND.


def _webp_sizes(raw: bytes) -> list[tuple[int, int]]:
    """Every canvas and frame size a WebP's RIFF header declares.

    Parsed from the container rather than from Pillow, because `Image.open`
    constructs the native decoder — and so reserves the declared canvas — before
    this module's own dimension bounds would ever get a say. A 204-byte VP8X can
    claim 6000x6000.
    """
    (riff_size,) = struct.unpack("<I", raw[4:8])
    # The RIFF length counts everything after it; a longer one is a lying header.
    if riff_size + 8 > len(raw) or riff_size < 4:
        raise IconRejected("ICON_INVALID_IMAGE")
    sizes: list[tuple[int, int]] = []
    offset = 12
    limit = min(len(raw), riff_size + 8)
    while offset + 8 <= limit:
        chunk_type = raw[offset : offset + 4]
        (length,) = struct.unpack("<I", raw[offset + 4 : offset + 8])
        body = raw[offset + 8 : offset + 8 + length]
        if len(body) < length:
            raise IconRejected("ICON_INVALID_IMAGE")
        if chunk_type == b"VP8X" and length >= 10:
            # 4 flag bytes, then canvas width-1 and height-1 as 24-bit LE.
            sizes.append(
                (
                    int.from_bytes(body[4:7], "little") + 1,
                    int.from_bytes(body[7:10], "little") + 1,
                )
            )
        elif chunk_type == b"ANMF" and length >= 12:
            # 3+3 bytes of offset, then frame width-1 and height-1 as 24-bit LE.
            sizes.append(
                (
                    int.from_bytes(body[6:9], "little") + 1,
                    int.from_bytes(body[9:12], "little") + 1,
                )
            )
        elif chunk_type == b"VP8 " and length >= 10:
            if body[3:6] != b"\x9d\x01\x2a":  # Keyframe sync code.
                raise IconRejected("ICON_INVALID_IMAGE")
            sizes.append(
                (
                    struct.unpack("<H", body[6:8])[0] & 0x3FFF,
                    struct.unpack("<H", body[8:10])[0] & 0x3FFF,
                )
            )
        elif chunk_type == b"VP8L" and length >= 5:
            if body[0] != 0x2F:
                raise IconRejected("ICON_INVALID_IMAGE")
            bits = int.from_bytes(body[1:5], "little")
            sizes.append(((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1))
        offset += 8 + length + (length & 1)  # Chunks are padded to even length.
    if not sizes:
        raise IconRejected("ICON_INVALID_IMAGE")
    return sizes


def _check_single_frame(image: Image.Image) -> None:
    """Reject APNG, animated WebP and anything else multi-frame.

    Reading `n_frames` makes the plugin parse the frame table, which is itself a
    decode of attacker-controlled structure — hence the guard. An unreadable
    frame count is a broken image, not a still one.
    """
    try:
        frames = getattr(image, "n_frames", 1)
        animated = bool(getattr(image, "is_animated", False))
    except IconRejected:
        raise
    except Exception:
        raise IconRejected("ICON_INVALID_IMAGE") from None
    if animated or not isinstance(frames, int) or frames > 1:
        raise IconRejected("ICON_ANIMATED")


#: Grayscale modes that carry more than 8 bits per pixel. A 16-bit grayscale
#: PNG arrives as `I;16` (Pillow's rawmode is `I;16B`, PNG being big-endian);
#: `I` is the 32-bit integer mode the same data widens into.
WIDE_GRAY_MODES = frozenset({"I", "I;16", "I;16B", "I;16L", "I;16N"})

#: Full scale for :data:`WIDE_GRAY_MODES` as PNG delivers them. 16-bit is the
#: deepest grayscale PNG defines, so `I`'s own 32-bit range is not the source's.
WIDE_GRAY_MAX = 65535


def _to_eight_bit(value: float) -> float:
    """One sample scaled from 0..65535 onto 0..255, rounded to nearest.

    Written as multiply-then-add because that is the *only* shape Pillow's
    `point` accepts on a wide mode: the "function" is called once with an
    `ImagePointTransform`, not per pixel, so anything else (`//`, a lookup
    table) raises instead of running.
    """
    return value * (255 / WIDE_GRAY_MAX) + 0.5


def _narrow_to_eight_bit(image: Image.Image) -> Image.Image:
    """Scale a >8-bit grayscale image down to 8 bits, keeping its tones.

    `convert()` out of a wide mode *clips* at 255 rather than scaling, so every
    tone above 1/257 of full scale would come out pure white — a 16-bit photo
    would store as a white square. Scaling first is what keeps the tones.

    Any `tRNS` transparency is a sample value in the source's own scale, so it
    cannot be carried into the 8-bit image as a key: 257 source tones share each
    8-bit tone, so a rescaled key makes up to 256 *opaque* tones transparent and
    deletes visible image content. The transparent pixels are therefore decided
    here, by exact comparison against the original samples, and leave as an
    alpha band rather than as a key.
    """
    if image.mode not in WIDE_GRAY_MODES:
        return image
    transparency = image.info.get("transparency")
    scaled = image.point(_to_eight_bit).convert("L")
    if not isinstance(transparency, int):
        return scaled
    # `point` cannot express equality on a wide mode (it is handed one affine
    # transform, not each pixel), so the mask comes from ImageMath, which needs
    # the samples in `I`. The comparison yields 1/0, hence the multiply.
    mask = ImageMath.lambda_eval(
        lambda args: (args["samples"] != transparency) * 255,
        samples=image.convert("I"),
    ).convert("L")
    narrowed = Image.merge("LA", (scaled, mask))
    # The alpha band is now the whole truth about transparency. Dropping the key
    # keeps a stale 16-bit sample value out of `info`, where a later `convert`
    # or `save` could read it back as an 8-bit one.
    narrowed.info.pop("transparency", None)
    return narrowed


def _output_mode(image: Image.Image) -> str:
    """RGBA when the source can be transparent, RGB otherwise.

    Palette images carry transparency in `info`, not in their bands, so the band
    test alone would flatten a transparent GIF-style PNG onto black.
    """
    if "A" in image.getbands() or "transparency" in image.info:
        return "RGBA"
    return "RGB"


def normalize_icon(
    raw: bytes,
    *,
    max_input_bytes: int = MAX_INPUT_BYTES,
    target_side: int | None = TARGET_SIDE,
    max_output_bytes: int | None = None,
) -> NormalizedIcon:
    """Validate `raw` and return the PNG to store, or raise `IconRejected`.

    The ordering is the security property: non-bytes, empty and oversized are
    settled without a decoder; format comes from magic bytes; dimensions come
    from the header; only then are pixels decoded.

    The three keyword-only parameters exist for W6 documents, which share this
    pipeline but not its limits. **Their defaults reproduce the icon behaviour
    byte for byte**, so the icon route — which passes none of them — is
    unchanged: `max_input_bytes` is the 2 MiB cap, `target_side` is the 256 px
    fit box (`None` re-encodes without downscaling at all), and
    `max_output_bytes` is unbounded (a number caps the re-encoded PNG and is the
    only way to reach `ICON_OUTPUT_TOO_LARGE`). `MAX_SOURCE_SIDE` and
    `MAX_SOURCE_PIXELS` are *not* parameters: they bound the decode itself and
    both callers want the same bound.
    """
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise IconRejected("ICON_INVALID_IMAGE")
    raw = bytes(raw)
    if not raw:
        raise IconRejected("ICON_EMPTY")
    if len(raw) > max_input_bytes:
        raise IconRejected("ICON_TOO_LARGE")
    if len(raw) < _MAGIC_WINDOW:
        raise IconRejected("ICON_UNSUPPORTED_FORMAT")

    expected_format = _sniff_format(raw)

    # Container-level checks, before `Image.open` builds a decoder: PNG chunk
    # integrity, and the WebP canvas and frame sizes, which Pillow would otherwise
    # allocate for while still inside `open`.
    if expected_format == "PNG":
        _validate_png_chunks(raw)
    elif expected_format == "WEBP":
        for size in _webp_sizes(raw):
            _check_header_dimensions(size)

    # No process-wide warning state is touched here. `Image.open` may still emit a
    # `DecompressionBombWarning`, but it is only a warning and the header check
    # below is the decision; above twice `MAX_IMAGE_PIXELS` Pillow raises
    # `DecompressionBombError` instead, which maps to the same contract code.
    try:
        with Image.open(io.BytesIO(raw), formats=list(ALLOWED_FORMATS)) as image:
            if image.format != expected_format:
                raise IconRejected("ICON_UNSUPPORTED_FORMAT")
            _check_header_dimensions(image.size)
            _check_single_frame(image)
            try:
                image.load()  # Full decode: truncation and corruption surface here.
                oriented = _narrow_to_eight_bit(ImageOps.exif_transpose(image) or image)
                converted = oriented.convert(_output_mode(oriented))
            except IconRejected:
                raise
            except Exception:
                raise IconRejected("ICON_INVALID_IMAGE") from None
    except IconRejected:
        raise
    except Image.DecompressionBombError:
        raise IconRejected("ICON_DIMENSIONS_EXCEEDED") from None
    except Image.DecompressionBombWarning:
        # Only reachable when a *caller* has made the warning an error; the bound
        # it reports is still a dimension bound.
        raise IconRejected("ICON_DIMENSIONS_EXCEEDED") from None
    except Exception:
        # Unreadable header, wrong plugin, truncated stream, bad palette.
        raise IconRejected("ICON_INVALID_IMAGE") from None

    # Never upscales: `thumbnail` is a no-op when the image already fits.
    # `target_side=None` skips the fit box entirely — documents keep their own
    # dimensions and are re-encoded, not resized.
    if target_side is not None:
        converted.thumbnail((target_side, target_side), Image.Resampling.LANCZOS)

    # Rebuild from raw pixel data. `converted` still carries the source's `info`
    # (EXIF, ICC, PNG text chunks) and `save` would copy parts of it forward;
    # a `frombytes` image has an empty `info` by construction, so there is no
    # strip list to keep up to date.
    clean = Image.frombytes(converted.mode, converted.size, converted.tobytes())
    buffer = io.BytesIO()
    clean.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()

    # A photographic JPEG can grow as a PNG, so the output bound is checked on
    # the encoded bytes rather than predicted from the dimensions. Unreachable
    # with the default `max_output_bytes=None`.
    if max_output_bytes is not None and len(data) > max_output_bytes:
        raise IconRejected("ICON_OUTPUT_TOO_LARGE")

    return NormalizedIcon(
        data=data,
        content_type=OUTPUT_CONTENT_TYPE,
        sha256=hashlib.sha256(data).hexdigest(),
        width=clean.width,
        height=clean.height,
    )


# --------------------------------------------------------------------------- #
# Storage. Caller's transaction, always: flush so the row is visible to the rest
# of the request (and so constraint violations surface here), never commit.
# --------------------------------------------------------------------------- #


def load_icon(db: Session, project_id: int) -> DeliveryProjectIcon | None:
    """The project's icon row, or None."""
    return db.scalar(
        select(DeliveryProjectIcon).where(DeliveryProjectIcon.project_id == project_id)
    )


def store_icon(
    db: Session, project_id: int, icon: NormalizedIcon, user_id: int
) -> DeliveryProjectIcon:
    """Insert the project's icon, or replace it in place and bump `version`.

    Replacing rather than delete-and-insert keeps `created_at` meaning "first
    icon" and keeps `version` monotonic for one project, which is what makes it
    a usable cache key for the route's `ETag`.
    """
    row = load_icon(db, project_id)
    if row is None:
        row = DeliveryProjectIcon(
            project_id=project_id,
            content_type=icon.content_type,
            data=icon.data,
            sha256=icon.sha256,
            width=icon.width,
            height=icon.height,
            byte_size=len(icon.data),
            version=1,
            uploaded_by_user_id=user_id,
        )
        db.add(row)
    else:
        row.content_type = icon.content_type
        row.data = icon.data
        row.sha256 = icon.sha256
        row.width = icon.width
        row.height = icon.height
        row.byte_size = len(icon.data)
        row.uploaded_by_user_id = user_id
        row.version = row.version + 1
    db.flush()
    return row


def delete_icon(db: Session, project_id: int) -> bool:
    """Delete the project's icon. True if there was one."""
    row = load_icon(db, project_id)
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True
