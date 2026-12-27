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
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps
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

#: Fallback for a code this module does not know, so a future caller cannot turn
#: a typo into a `KeyError` traceback.
_FALLBACK_MESSAGE = _MESSAGES["ICON_INVALID_IMAGE"]


class IconRejected(Exception):
    """An upload was refused. `code` is the contract code; the message is fixed.

    Never carries decoder output, the payload, or any measurement of it.
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(_MESSAGES.get(code, _FALLBACK_MESSAGE))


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


def _output_mode(image: Image.Image) -> str:
    """RGBA when the source can be transparent, RGB otherwise.

    Palette images carry transparency in `info`, not in their bands, so the band
    test alone would flatten a transparent GIF-style PNG onto black.
    """
    if "A" in image.getbands() or "transparency" in image.info:
        return "RGBA"
    return "RGB"


def normalize_icon(raw: bytes) -> NormalizedIcon:
    """Validate `raw` and return the PNG to store, or raise `IconRejected`.

    The ordering is the security property: non-bytes, empty and oversized are
    settled without a decoder; format comes from magic bytes; dimensions come
    from the header; only then are pixels decoded.
    """
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise IconRejected("ICON_INVALID_IMAGE")
    raw = bytes(raw)
    if not raw:
        raise IconRejected("ICON_EMPTY")
    if len(raw) > MAX_INPUT_BYTES:
        raise IconRejected("ICON_TOO_LARGE")
    if len(raw) < _MAGIC_WINDOW:
        raise IconRejected("ICON_UNSUPPORTED_FORMAT")

    expected_format = _sniff_format(raw)

    # Pillow's own decompression-bomb check fires inside `Image.open`, and below
    # its `DecompressionBombError` threshold it only *warns*. The warning is
    # turned into an exception for the duration of this call instead of lowering
    # the module-global `Image.MAX_IMAGE_PIXELS`, which every thread in the
    # process shares and which a concurrent upload would see half-applied.
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(raw), formats=list(ALLOWED_FORMATS)) as image:
                if image.format != expected_format:
                    raise IconRejected("ICON_UNSUPPORTED_FORMAT")
                _check_header_dimensions(image.size)
                _check_single_frame(image)
                try:
                    image.load()  # Full decode: truncation and corruption surface here.
                    oriented = ImageOps.exif_transpose(image) or image
                    converted = oriented.convert(_output_mode(oriented))
                except IconRejected:
                    raise
                except Exception:
                    raise IconRejected("ICON_INVALID_IMAGE") from None
        except IconRejected:
            raise
        except Image.DecompressionBombWarning:
            raise IconRejected("ICON_DIMENSIONS_EXCEEDED") from None
        except Image.DecompressionBombError:
            raise IconRejected("ICON_DIMENSIONS_EXCEEDED") from None
        except Exception:
            # Unreadable header, wrong plugin, truncated stream, bad palette.
            raise IconRejected("ICON_INVALID_IMAGE") from None

    # Never upscales: `thumbnail` is a no-op when the image already fits.
    converted.thumbnail((TARGET_SIDE, TARGET_SIDE), Image.Resampling.LANCZOS)

    # Rebuild from raw pixel data. `converted` still carries the source's `info`
    # (EXIF, ICC, PNG text chunks) and `save` would copy parts of it forward;
    # a `frombytes` image has an empty `info` by construction, so there is no
    # strip list to keep up to date.
    clean = Image.frombytes(converted.mode, converted.size, converted.tobytes())
    buffer = io.BytesIO()
    clean.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()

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
