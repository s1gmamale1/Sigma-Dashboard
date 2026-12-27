"""W5 project icons: the validation pipeline and the storage helpers.

Every fixture here is generated in code — there is not a single image file in
the repository and nothing below reads one. That is not tidiness: an icon
validator's whole job is to be fed hostile bytes, and bytes written by the test
are bytes whose *exact* shape (a lying header, a trailing payload, a truncation
at a chosen offset) the assertions can depend on.

Three groups:

1. **Accepts** — PNG, JPEG and WebP, with the output proved to be a PNG that
   carries none of the input's metadata, orientation or surplus bytes.
2. **Rejects** — one test per contract code, including the shapes that only
   look like images (SVG, GIF, HTML) and the ones that are images but lie about
   their size.
3. **Storage** — insert, replace, load and delete inside the caller's
   transaction, on SQLite by default and on PostgreSQL when ``SIGMA_TEST_PG_URL``
   is set (the ``db_engine`` fixture in conftest decides which).
"""

from __future__ import annotations

import io
import struct
import threading
import warnings
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from PIL import Image, PngImagePlugin
from sqlalchemy import CheckConstraint, LargeBinary, create_engine, inspect, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import icons
from backend.app.icons import IconRejected, NormalizedIcon, normalize_icon
from backend.app.models import DeliveryProject, DeliveryProjectIcon, User
from backend.tests._pg_helper import ALEMBIC_INI, requires_pg, throwaway_database
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)

#: The revision this file adds, and the one it revises.
W5_REVISION = "0004_project_icons"
W4_REVISION = "0003_delivery_core"

SYNTHETIC_HASH = "$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsynt"

#: A string that must never appear in a stored icon. Planted in PNG text chunks,
#: EXIF and trailing bytes.
CANARY = b"SIGMA-W5-CANARY-MUST-NOT-SURVIVE"


# --------------------------------------------------------------------------- #
# Synthetic image builders.
# --------------------------------------------------------------------------- #


def _image(size: tuple[int, int] = (300, 200), mode: str = "RGB") -> Image.Image:
    """A non-uniform image, so a resize or a rotation is visible in the pixels.

    A flat fill would survive any transform unchanged and prove nothing.
    """
    image = Image.new(mode, size)
    width, height = size
    for x in range(width):
        for y in range(height):
            value = (x * 7 % 256, y * 11 % 256, (x + y) % 256)
            image.putpixel((x, y), value + (255,) if mode == "RGBA" else value)
    return image


def _encode(image: Image.Image, fmt: str, **kwargs: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def _png(size: tuple[int, int] = (300, 200), mode: str = "RGB", **kwargs: object) -> bytes:
    return _encode(_image(size, mode), "PNG", **kwargs)


def _jpeg(size: tuple[int, int] = (300, 200), **kwargs: object) -> bytes:
    return _encode(_image(size), "JPEG", **kwargs)


def _webp(size: tuple[int, int] = (300, 200), **kwargs: object) -> bytes:
    return _encode(_image(size), "WEBP", lossless=True, **kwargs)


def _animated(fmt: str) -> bytes:
    """A three-frame animation in `fmt` (PNG → APNG, WEBP → animated WebP).

    The frames must *differ*: both encoders drop a frame identical to the one
    before it, which would quietly leave a one-frame file and a test that passes
    for no reason.
    """
    frames = [Image.new("RGB", (32, 32), (shade * 80, 10, 10)) for shade in range(1, 4)]
    return _encode(
        frames[0], fmt, save_all=True, append_images=frames[1:], duration=100, loop=0
    )


def _png_claiming_size(width: int, height: int) -> bytes:
    """A real, tiny PNG whose IHDR *claims* to be ``width`` x ``height``.

    This is how the "huge dimensions" cases stay cheap and, more importantly,
    honest: the pipeline promises to decide on the header before it allocates a
    pixel buffer, so the test must hand it a header that would be ruinous to
    believe and a body that is 8x8. Rewriting IHDR means recomputing its CRC —
    Pillow checks it, and a test whose fixture is rejected for a bad checksum
    would pass for the wrong reason.
    """
    raw = _png((8, 8))
    start = raw.index(b"IHDR") - 4  # back up over the 4-byte length field
    length = struct.unpack(">I", raw[start : start + 4])[0]
    chunk_type = raw[start + 4 : start + 8]
    payload = bytearray(raw[start + 8 : start + 8 + length])
    payload[0:4] = struct.pack(">I", width)
    payload[4:8] = struct.pack(">I", height)
    crc = struct.pack(">I", zlib.crc32(chunk_type + bytes(payload)) & 0xFFFFFFFF)
    end = start + 8 + length + 4
    return raw[: start + 8] + bytes(payload) + crc + raw[end:]


def _webp_claiming_canvas(width: int, height: int) -> bytes:
    """A tiny WebP whose VP8X *canvas* claims ``width`` x ``height``.

    The same trick as `_png_claiming_size`, for the format where it matters most:
    `Image.open` hands the declared canvas straight to the native decoder, so a
    200-byte header claiming 6000x6000 is an allocation the validator must refuse
    before Pillow ever sees it. The real bitstream below stays 8x8.
    """
    body = _webp((8, 8))
    canvas = (
        b"\x00\x00\x00\x00"
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    payload = b"VP8X" + struct.pack("<I", len(canvas)) + canvas + body[12:]
    return b"RIFF" + struct.pack("<I", len(payload) + 4) + b"WEBP" + payload


def _oriented_jpeg(orientation: int = 6) -> bytes:
    """A landscape JPEG tagged with an EXIF orientation that transposes it.

    Orientation 6 means "rotate 90° clockwise to display", so a correct pipeline
    turns a 40x20 source into a 20x40 output. The dimensions swapping is the
    assertion: it cannot happen by accident and it cannot happen if the tag was
    ignored.
    """
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010E] = CANARY.decode()  # ImageDescription, a metadata-strip canary
    return _encode(_image((40, 20)), "JPEG", exif=exif.tobytes())


# --------------------------------------------------------------------------- #
# 1. Accepts.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "raw"),
    [("png", _png()), ("jpeg", _jpeg()), ("webp", _webp())],
)
def test_every_allowed_input_format_normalizes_to_a_png(name: str, raw: bytes) -> None:
    icon = normalize_icon(raw)

    assert isinstance(icon, NormalizedIcon)
    assert icon.content_type == "image/png"
    assert icon.data.startswith(b"\x89PNG\r\n\x1a\n"), name
    # Re-read the output: the declared dimensions must be the real ones.
    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.format == "PNG"
        assert (out.width, out.height) == (icon.width, icon.height)
    assert icon.sha256 == __import__("hashlib").sha256(icon.data).hexdigest()


def test_the_result_is_frozen_so_a_caller_cannot_desynchronize_it() -> None:
    """`sha256`, `width` and `height` describe `data`; a mutable result would let
    a caller store a digest of bytes it then replaced."""
    icon = normalize_icon(_png())
    with pytest.raises(Exception):  # noqa: B017 — dataclasses.FrozenInstanceError
        icon.data = b"other"  # type: ignore[misc]


def test_an_image_with_transparency_keeps_its_alpha_channel() -> None:
    source = _image((64, 64), mode="RGBA")
    source.putpixel((0, 0), (255, 0, 0, 0))
    icon = normalize_icon(_encode(source, "PNG"))

    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.mode == "RGBA"
        assert out.getpixel((0, 0))[3] == 0


def test_a_palette_png_with_transparency_is_not_flattened_onto_black() -> None:
    """Palette transparency lives in `info`, not in the bands, so the band test
    alone would silently composite it."""
    source = Image.new("P", (16, 16), 0)
    source.putpalette([255, 0, 0] * 256)
    raw = _encode(source, "PNG", transparency=0)

    with Image.open(io.BytesIO(normalize_icon(raw).data)) as out:
        assert out.mode == "RGBA"


#: A 16-bit grayscale sample and the 8-bit tone it has to become. 16384 and
#: 32768 are the quarter and half tones a clipping `convert()` turns white.
SIXTEEN_BIT_TONES = [(0, 0), (16384, 64), (32768, 128), (65535, 255)]


def _gray16_png(values: list[int], **kwargs: object) -> bytes:
    """A 1-pixel-tall 16-bit grayscale PNG of `values`."""
    source = Image.new("I;16", (len(values), 1))
    source.putdata(values)
    raw = _encode(source, "PNG", **kwargs)
    with Image.open(io.BytesIO(raw)) as check:  # the fixture really is 16-bit
        assert check.mode == "I;16", check.mode
    return raw


def test_a_sixteen_bit_grayscale_png_keeps_its_tones() -> None:
    """`convert()` out of a 16-bit mode *clips* at 255 instead of scaling, so
    every tone above 1/257 of full scale came out pure white: a 16-bit photo
    stored as a white square, accepted rather than rejected."""
    icon = normalize_icon(_gray16_png([value for value, _ in SIXTEEN_BIT_TONES]))

    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.size == (len(SIXTEEN_BIT_TONES), 1)
        stored = [out.convert("RGB").getpixel((x, 0))[0] for x in range(out.width)]
    for (source, expected), actual in zip(SIXTEEN_BIT_TONES, stored, strict=True):
        assert abs(actual - expected) <= 1, (source, expected, actual)


def test_a_sixteen_bit_grayscale_ramp_keeps_its_tones_distinct() -> None:
    """The failure the single samples above describe, as the operator sees it:
    a gradient collapsing to two tones."""
    ramp = [round(step * 65535 / 7) for step in range(8)]
    icon = normalize_icon(_gray16_png(ramp))

    with Image.open(io.BytesIO(icon.data)) as out:
        stored = [out.convert("RGB").getpixel((x, 0))[0] for x in range(out.width)]
    assert len(set(stored)) == len(ramp), stored
    assert stored == sorted(stored), stored


def test_sixteen_bit_grayscale_transparency_survives_the_rescale() -> None:
    """`tRNS` on a 16-bit image is a sample value in the *source's* scale, so the
    pixels it masks have to be decided before the pixels are narrowed, or it
    masks a different tone, or none."""
    values = [value for value, _ in SIXTEEN_BIT_TONES]
    icon = normalize_icon(_gray16_png(values, transparency=32768))

    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.mode == "RGBA"
        alpha = [out.getpixel((x, 0))[3] for x in range(out.width)]
    assert alpha == [255, 255, 0, 255], alpha


@pytest.mark.parametrize(
    ("values", "transparency", "expected_alpha"),
    [
        # Neighbours of the key, inside the 257 source tones that share one
        # 8-bit tone with it. Only the exact sample is transparent.
        ([32767, 32768, 32769, 32800], 32768, [255, 0, 255, 255]),
        # The same at the bottom of the range, where a rescaled key of 0 would
        # have swallowed every tone below 1/257 of full scale.
        ([0, 1, 2, 300], 0, [0, 255, 255, 255]),
        # And at the top.
        ([65535, 65534, 65300, 0], 65535, [0, 255, 255, 255]),
    ],
)
def test_sixteen_bit_transparency_does_not_spread_to_neighbouring_tones(
    values: list[int], transparency: int, expected_alpha: list[int]
) -> None:
    """Rescaling the key itself passed the widely spaced case above and still
    deleted image content: 257 source tones quantize onto each 8-bit tone, so a
    rescaled key matched up to 256 *opaque* ones. The alpha band is derived from
    the original samples instead."""
    icon = normalize_icon(_gray16_png(values, transparency=transparency))

    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.mode == "RGBA"
        alpha = [out.getpixel((x, 0))[3] for x in range(out.width)]
    assert alpha == expected_alpha, (values, transparency, alpha)


def test_sixteen_bit_transparency_keeps_the_tones_of_the_opaque_pixels() -> None:
    """The alpha band is the only thing the key decides: the grayscale is scaled
    exactly as it is without one."""
    values = [value for value, _ in SIXTEEN_BIT_TONES]
    icon = normalize_icon(_gray16_png(values, transparency=values[2]))

    with Image.open(io.BytesIO(icon.data)) as out:
        stored = [out.getpixel((x, 0))[0] for x in range(out.width)]
    for (source, expected), actual in zip(SIXTEEN_BIT_TONES, stored, strict=True):
        assert abs(actual - expected) <= 1, (source, expected, actual)


@pytest.mark.parametrize("mode", ["L", "RGB"])
def test_eight_bit_sources_are_untouched_by_the_rescale(mode: str) -> None:
    """The control: the scaling only applies to modes wider than 8 bits."""
    source = Image.new(mode, (4, 1))
    tones = [0, 64, 128, 255]
    source.putdata(tones if mode == "L" else [(tone, tone, tone) for tone in tones])
    icon = normalize_icon(_encode(source, "PNG"))

    with Image.open(io.BytesIO(icon.data)) as out:
        assert [out.convert("RGB").getpixel((x, 0))[0] for x in range(4)] == tones


def test_an_oversized_image_is_downscaled_into_the_fit_box() -> None:
    icon = normalize_icon(_png((1024, 512)))

    assert (icon.width, icon.height) == (256, 128)  # aspect ratio preserved
    assert max(icon.width, icon.height) == icons.TARGET_SIDE


@pytest.mark.parametrize("size", [(16, 16), (255, 200), (256, 256)])
def test_an_image_that_already_fits_is_never_upscaled(size: tuple[int, int]) -> None:
    icon = normalize_icon(_png(size))
    assert (icon.width, icon.height) == size


def test_png_text_chunks_do_not_survive_the_re_encode() -> None:
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", CANARY.decode())
    meta.add_text("Software", CANARY.decode())
    raw = _png(pnginfo=meta)
    assert CANARY in raw, "the fixture must actually carry the canary"

    icon = normalize_icon(raw)

    assert CANARY not in icon.data
    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.info.get("Comment") is None
        assert out.text == {} if hasattr(out, "text") else True


def test_exif_and_icc_profiles_do_not_survive_the_re_encode() -> None:
    # A minimal but structurally valid ICC profile header is enough: the test is
    # that the bytes are gone, not that Pillow understood them.
    profile = b"\x00\x00\x02\x0cADBE" + CANARY + b"\x00" * 480
    raw = _encode(_image((64, 64)), "JPEG", icc_profile=profile)
    assert CANARY in raw

    icon = normalize_icon(raw)

    assert CANARY not in icon.data
    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.info.get("icc_profile") is None
        assert out.getexif() == Image.Exif()


def test_exif_orientation_is_applied_before_the_image_is_stripped() -> None:
    raw = _oriented_jpeg(orientation=6)
    with Image.open(io.BytesIO(raw)) as probe:
        assert probe.size == (40, 20), "the stored pixels are landscape"
        assert probe.getexif()[0x0112] == 6

    icon = normalize_icon(raw)

    # Rotated: the 40x20 source is displayed as 20x40.
    assert (icon.width, icon.height) == (20, 40)
    # ...and the tag that said so is gone, so nothing rotates it twice.
    with Image.open(io.BytesIO(icon.data)) as out:
        assert out.getexif() == Image.Exif()
    assert CANARY not in icon.data


def test_bytes_appended_after_the_image_are_dropped() -> None:
    """The polyglot case: a valid PNG with a payload glued to its tail. Pillow
    reads the image and ignores the rest, so a pass-through store would hand the
    payload back out under an `image/png` content type."""
    raw = _png((64, 64)) + CANARY * 64
    assert CANARY in raw

    icon = normalize_icon(raw)

    assert CANARY not in icon.data
    assert len(icon.data) < len(raw)


def test_a_zip_glued_to_a_png_does_not_reach_storage() -> None:
    """The same shape with a real container: PNG header, ZIP end-of-archive."""
    raw = _png((32, 32)) + b"PK\x05\x06" + b"\x00" * 18
    icon = normalize_icon(raw)
    assert b"PK\x05\x06" not in icon.data


def test_the_same_input_normalizes_deterministically() -> None:
    """Two uploads of identical bytes must produce identical rows, or the route's
    digest is not a cache validator."""
    raw = _png((100, 50))
    first, second = normalize_icon(raw), normalize_icon(raw)
    assert first == second


# --------------------------------------------------------------------------- #
# 2. Rejects. One test, or one parametrized case, per contract code.
# --------------------------------------------------------------------------- #


def _rejects(raw: object, code: str) -> IconRejected:
    __tracebackhide__ = True
    with pytest.raises(IconRejected) as excinfo:
        normalize_icon(raw)  # type: ignore[arg-type]
    assert excinfo.value.code == code, f"expected {code}, got {excinfo.value.code}"
    return excinfo.value


def test_empty_input_is_rejected_before_any_decoder_runs() -> None:
    _rejects(b"", "ICON_EMPTY")


@pytest.mark.parametrize("raw", [None, "a string", 12, [1, 2, 3], object()])
def test_non_bytes_input_is_rejected_without_a_type_error(raw: object) -> None:
    """A caller that forgot to read the body gets a contract code, not a
    `TypeError` traceback out of Pillow."""
    _rejects(raw, "ICON_INVALID_IMAGE")


@pytest.mark.parametrize("wrapper", [bytearray, memoryview])
def test_bytes_like_input_is_accepted(wrapper: object) -> None:
    icon = normalize_icon(wrapper(_png((32, 32))))  # type: ignore[operator]
    assert icon.width == 32


def test_input_over_two_mebibytes_is_rejected_before_decoding() -> None:
    # Prefixed with a real PNG magic so the rejection cannot be the format check
    # doing the work by accident.
    oversized = _png((8, 8)) + b"\x00" * icons.MAX_INPUT_BYTES
    assert len(oversized) > icons.MAX_INPUT_BYTES
    _rejects(oversized, "ICON_TOO_LARGE")


def test_input_exactly_at_the_limit_is_not_rejected_for_size() -> None:
    """The cap is inclusive; an off-by-one here would reject a legal upload."""
    at_limit = _png((8, 8))
    padded = at_limit + b"\x00" * (icons.MAX_INPUT_BYTES - len(at_limit))
    assert len(padded) == icons.MAX_INPUT_BYTES
    normalize_icon(padded)  # trailing padding is dropped, see the polyglot tests


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'),
        ("svg_with_xml_prolog", b'<?xml version="1.0"?><svg width="1" height="1"/>'),
        ("html", b"<!DOCTYPE html><html><body>not an icon</body></html>"),
        ("gif", b"GIF89a\x01\x00\x01\x00\x00\x00\x00;" + b"\x00" * 32),
        ("bmp", b"BM" + b"\x00" * 60),
        ("ico", b"\x00\x00\x01\x00\x01\x00" + b"\x00" * 60),
        ("tiff", b"II*\x00" + b"\x00" * 60),
        ("pdf", b"%PDF-1.7\n" + b"\x00" * 60),
        ("plain_text", b"this is not an image at all, not even close"),
    ],
)
def test_formats_outside_the_allowlist_are_rejected(name: str, raw: bytes) -> None:
    """SVG in particular: it is a document with script and external references,
    and no amount of re-encoding makes it safe to serve from our origin."""
    _rejects(raw, "ICON_UNSUPPORTED_FORMAT")


def test_a_gif_renamed_by_a_png_header_is_rejected_on_the_decoded_format() -> None:
    """Magic bytes say PNG, the body is a GIF. The format the decoder actually
    produced is compared back against the sniff, so neither side alone decides."""
    raw = b"\x89PNG\r\n\x1a\n" + b"GIF89a" + b"\x00" * 64
    # Rejected either as an unreadable PNG or on the format mismatch; both are
    # refusals, and which one fires is Pillow's business, not the contract's.
    assert _rejects(raw, "ICON_INVALID_IMAGE").code == "ICON_INVALID_IMAGE"


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("too_wide", (4097, 8)),
        ("too_tall", (8, 4097)),
        ("too_many_pixels_within_side_limit", (4096, 4000)),
        ("pillow_bomb_warning_threshold", (10_000, 10_000)),
        ("pillow_bomb_error_threshold", (20_000, 20_000)),
    ],
)
def test_images_whose_header_declares_huge_dimensions_are_rejected(
    name: str, size: tuple[int, int]
) -> None:
    """Decided from the header: every fixture here is an 8x8 PNG wearing a giant
    IHDR, so a pipeline that allocated first would be the thing under test.

    The last two cross Pillow's own decompression-bomb thresholds (warning, then
    error); both must arrive as the contract's code rather than as a `Warning`
    escaping into the caller.
    """
    raw = _png_claiming_size(*size)
    assert len(raw) < 1024, "the fixture must stay tiny — that is the point"
    _rejects(raw, "ICON_DIMENSIONS_EXCEEDED")


def test_an_image_at_the_dimension_limits_is_accepted() -> None:
    """4096 per side and 16 megapixels are both inclusive. The body is still 8x8,
    so this asserts on the *bounds check*, not on a 16-megapixel decode."""
    for size in ((4096, 3906), (4000, 4000)):
        assert size[0] <= icons.MAX_SOURCE_SIDE and size[1] <= icons.MAX_SOURCE_SIDE
        assert size[0] * size[1] <= icons.MAX_SOURCE_PIXELS
        # The header lies, so the decode fails — but on the *image*, not the
        # bounds: reaching ICON_INVALID_IMAGE proves the size check let it past.
        _rejects(_png_claiming_size(*size), "ICON_INVALID_IMAGE")


@pytest.mark.parametrize("size", [(0, 8), (8, 0), (0, 0)])
def test_a_zero_dimension_header_is_rejected(size: tuple[int, int]) -> None:
    _rejects(_png_claiming_size(*size), "ICON_INVALID_IMAGE")


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"], ids=["apng", "animated_webp"])
def test_animated_input_is_rejected(fmt: str) -> None:
    """An animation that normalized to its first frame would silently discard
    what the user uploaded; one that normalized whole would be a moving icon the
    contract does not allow."""
    raw = _animated(fmt)
    with Image.open(io.BytesIO(raw)) as probe:
        assert probe.n_frames == 3, "the fixture must really be animated"
    _rejects(raw, "ICON_ANIMATED")


def test_a_single_frame_png_saved_with_save_all_is_still_accepted() -> None:
    """`n_frames == 1` is not animation: APNG-encoding a single frame must not
    be swept up by the animation check."""
    raw = _encode(_image((32, 32)), "PNG", save_all=True, duration=100)
    assert normalize_icon(raw).width == 32


@pytest.mark.parametrize("keep", [0.1, 0.3, 0.6, 0.9])
def test_truncated_images_are_rejected(keep: float) -> None:
    """Truncation is the common corruption (an aborted upload), and Pillow's
    default is to *tolerate* a short stream and return grey rows, so this is the
    case that proves the full decode is really forced."""
    raw = _png((200, 200))
    _rejects(raw[: int(len(raw) * keep)], "ICON_INVALID_IMAGE")


def test_a_truncated_jpeg_is_rejected_rather_than_padded_with_grey() -> None:
    raw = _jpeg((200, 200))
    _rejects(raw[: len(raw) // 2], "ICON_INVALID_IMAGE")


def test_a_png_with_corrupted_pixel_data_is_rejected() -> None:
    """Header, IHDR and CRCs intact; the compressed pixel stream is garbage. The
    only thing that can catch this is decoding every row."""
    raw = bytearray(_png((120, 120)))
    start = raw.index(b"IDAT") + 4
    for offset in range(start, min(start + 400, len(raw))):
        raw[offset] ^= 0xFF
    _rejects(bytes(raw), "ICON_INVALID_IMAGE")


def test_a_header_only_png_is_rejected() -> None:
    _rejects(_png((8, 8))[:8], "ICON_UNSUPPORTED_FORMAT")


def test_a_png_with_a_bad_idat_crc_is_rejected() -> None:
    """Every byte is a real PNG's except one checksum. Pillow decodes it happily
    and the re-encode would launder the corruption into a valid output, so only a
    chunk-level integrity walk can refuse it."""
    raw = bytearray(_png((64, 64)))
    start = raw.index(b"IDAT") - 4  # back up over the length field
    length = struct.unpack(">I", bytes(raw[start : start + 4]))[0]
    raw[start + 8 + length] ^= 0xFF  # first byte of that chunk's CRC
    _rejects(bytes(raw), "ICON_INVALID_IMAGE")


def test_a_png_whose_iend_is_missing_is_rejected() -> None:
    """Truncation at a chunk boundary: every chunk still present is intact and
    its CRC checks out, so the absent terminator is the only difference from a
    complete file — and Pillow does not care about it."""
    raw = _png((64, 64))
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND"))
    assert raw.endswith(iend)
    _rejects(raw[: -len(iend)], "ICON_INVALID_IMAGE")


# --------------------------------------------------------------------------- #
# 2b. PNG chunk semantics (icons review r2, Minor). Pillow accepts every fixture
# below and the re-encode would launder it into a valid output image, so the
# chunk walk is the only thing that can refuse them. Each is a real PNG with
# recomputed CRCs — a stale checksum would be rejected for the wrong reason.
# --------------------------------------------------------------------------- #


def _chunk(chunk_type: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", zlib.crc32(chunk_type + payload) & 0xFFFFFFFF)
    )


def _chunks(raw: bytes) -> list[tuple[bytes, bytes]]:
    """`(type, payload)` for every chunk in `raw`, signature stripped."""
    out: list[tuple[bytes, bytes]] = []
    offset = 8
    while offset + 8 <= len(raw):
        (length,) = struct.unpack(">I", raw[offset : offset + 4])
        out.append((raw[offset + 4 : offset + 8], raw[offset + 8 : offset + 8 + length]))
        offset += 12 + length
    return out


def _rebuild(chunks: list[tuple[bytes, bytes]]) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"".join(_chunk(t, p) for t, p in chunks)


def _idat_png(payload: bytes, source: bytes | None = None) -> bytes:
    """`source`'s IHDR with every IDAT replaced by one carrying `payload`."""
    chunks = [
        (t, p) for t, p in _chunks(source or _png((8, 8))) if t != b"IDAT"
    ]
    return _rebuild(chunks[:1] + [(b"IDAT", payload)] + chunks[1:])


def test_a_png_with_a_nonempty_iend_is_rejected() -> None:
    chunks = [(t, b"x" if t == b"IEND" else p) for t, p in _chunks(_png((32, 32)))]
    _rejects(_rebuild(chunks), "ICON_INVALID_IMAGE")


def test_a_png_with_a_duplicate_ihdr_is_rejected() -> None:
    chunks = _chunks(_png((32, 32)))
    _rejects(_rebuild([chunks[0], chunks[0], *chunks[1:]]), "ICON_INVALID_IMAGE")


def test_a_png_whose_ihdr_is_not_the_first_chunk_is_rejected() -> None:
    chunks = _chunks(_png((32, 32)))
    _rejects(_rebuild([(b"tEXt", b"k\x00v"), *chunks]), "ICON_INVALID_IMAGE")


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        ("bit depth 0", 8, 0),
        ("bit depth 3", 8, 3),
        ("bit depth 32", 8, 32),
        ("colour type 1", 9, 1),
        ("colour type 5", 9, 5),
        ("compression method", 10, 1),
        ("filter method", 11, 1),
        ("interlace method", 12, 2),
    ],
)
def test_a_png_with_invalid_ihdr_fields_is_rejected(name: str, field: int, value: int) -> None:
    """Thirteen bytes of IHDR describe the image; a decoder that disagrees with
    any of them is running on structure nobody validated."""
    chunks = _chunks(_png((32, 32)))
    payload = bytearray(chunks[0][1])
    payload[field] = value
    _rejects(_rebuild([(b"IHDR", bytes(payload)), *chunks[1:]]), "ICON_INVALID_IMAGE")


def test_a_png_carrying_an_unknown_critical_chunk_is_rejected() -> None:
    """A critical chunk a decoder does not define must not be decoded at all."""
    chunks = _chunks(_png((32, 32)))
    _rejects(_rebuild([chunks[0], (b"ABCD", b""), *chunks[1:]]), "ICON_INVALID_IMAGE")


def test_an_unknown_ancillary_chunk_is_still_accepted() -> None:
    """The mirror of the case above: lowercase-first means "safe to ignore", and
    ordinary PNGs carry plenty of them."""
    chunks = _chunks(_png((32, 32)))
    icon = normalize_icon(_rebuild([chunks[0], (b"mkBS", b"junk"), *chunks[1:]]))
    assert (icon.width, icon.height) == (32, 32)


def test_a_png_whose_idat_stream_has_no_zlib_trailer_is_rejected() -> None:
    """Pillow has all the pixels it needs before the adler32 and never asks
    whether the stream finished, so only `decompressobj.eof` can tell."""
    raw = _png((64, 64))
    stream = b"".join(p for t, p in _chunks(raw) if t == b"IDAT")
    _rejects(_idat_png(stream[:-4], raw), "ICON_INVALID_IMAGE")


def test_a_png_whose_idat_inflates_past_its_declared_size_is_rejected() -> None:
    """The decompression is capped at what the validated IHDR implies, so a
    stream that keeps producing pixels for an 8x8 image is refused mid-inflate
    rather than buffered."""
    bomb = zlib.compress(b"\x00" * (4 * 1024 * 1024), 9)
    assert len(bomb) < 32 * 1024, "the fixture must stay small — that is the point"
    _rejects(_idat_png(bomb), "ICON_INVALID_IMAGE")


@pytest.mark.parametrize("mode", ["L", "LA", "P", "RGB", "RGBA"])
def test_every_legitimate_png_colour_type_is_still_accepted(mode: str) -> None:
    """The bit-depth/colour-type table has to admit real encoders' output."""
    icon = normalize_icon(_encode(_image((32, 32), "RGBA").convert(mode), "PNG"))
    assert (icon.width, icon.height) == (32, 32)


def test_bytes_after_a_valid_iend_are_still_tolerated() -> None:
    """Unchanged behaviour: the re-encode drops them, and that is covered
    elsewhere — this pins that the stricter walk did not start refusing them."""
    icon = normalize_icon(_png((32, 32)) + CANARY)
    assert CANARY not in icon.data


def test_an_oversized_webp_header_never_reaches_image_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The WebP canvas is parsed out of the RIFF header by this module, because
    `Image.open` reserves the declared canvas inside the native decoder before any
    application-level bound would get a say."""
    raw = _webp_claiming_canvas(6000, 6000)
    assert len(raw) < 1024, "the fixture must stay tiny — that is the point"

    def _forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Image.open was reached for an oversized WebP canvas")

    monkeypatch.setattr(Image, "open", _forbidden)
    _rejects(raw, "ICON_DIMENSIONS_EXCEEDED")


def test_an_oversized_webp_frame_is_rejected_from_the_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sane canvas with an outsized ANMF frame: frame dimensions are declared
    separately, so bounding the canvas alone is not enough."""
    canvas = b"\x00\x00\x00\x00" + (8).to_bytes(3, "little") + (8).to_bytes(3, "little")
    frame = (
        b"\x00" * 6  # frame offset x, y
        + (5999).to_bytes(3, "little")
        + (5999).to_bytes(3, "little")
        + b"\x00" * 4  # duration and flags
    )
    payload = (
        b"VP8X" + struct.pack("<I", len(canvas)) + canvas
        + b"ANMF" + struct.pack("<I", len(frame)) + frame
    )
    raw = b"RIFF" + struct.pack("<I", len(payload) + 4) + b"WEBP" + payload

    def _forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Image.open was reached for an oversized WebP frame")

    monkeypatch.setattr(Image, "open", _forbidden)
    _rejects(raw, "ICON_DIMENSIONS_EXCEEDED")


@pytest.mark.parametrize(
    ("name", "mutate"),
    [
        ("riff_length_lies", lambda raw: raw[:4] + struct.pack("<I", len(raw) * 4) + raw[8:]),
        ("no_image_chunk", lambda raw: raw[:12]),
        ("chunk_body_truncated", lambda raw: raw[:-8]),
    ],
)
def test_a_malformed_webp_header_is_rejected(name: str, mutate: object) -> None:
    _rejects(mutate(_webp((64, 64))), "ICON_INVALID_IMAGE")  # type: ignore[operator]


def test_a_webp_with_a_corrupt_bitstream_signature_is_rejected() -> None:
    raw = _webp((64, 64))
    assert raw[12:16] == b"VP8L" and raw[20] == 0x2F, "fixture: a lossless WebP"
    _rejects(raw[:20] + b"\x00" + raw[21:], "ICON_INVALID_IMAGE")


def test_rejection_messages_never_quote_the_decoder_or_the_payload() -> None:
    """The message is rendered to end users and written to logs, so it must be
    one of this module's own fixed strings — never Pillow's, which name plugins,
    offsets and buffer internals."""
    samples: list[tuple[object, str]] = [
        (b"", "ICON_EMPTY"),
        (b"\x00" * (icons.MAX_INPUT_BYTES + 1), "ICON_TOO_LARGE"),
        (b"<svg/>" + b"\x00" * 40, "ICON_UNSUPPORTED_FORMAT"),
        (_png((200, 200))[:300], "ICON_INVALID_IMAGE"),
        (_png_claiming_size(9000, 9000), "ICON_DIMENSIONS_EXCEEDED"),
        (_animated("PNG"), "ICON_ANIMATED"),
    ]
    seen = set()
    for raw, code in samples:
        error = _rejects(raw, code)
        message = str(error)
        assert message in icons._MESSAGES.values()
        for forbidden in ("Traceback", "PIL", "Pillow", "decoder", "buffer", "0x"):
            assert forbidden not in message, (code, forbidden)
        seen.add(code)
    assert seen == set(icons._MESSAGES), "every contract code must be exercised here"


def test_normalize_icon_touches_neither_the_filesystem_nor_the_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pillow opens paths and, with some plugins, follows references. The
    pipeline is handed an in-memory buffer and must never reach for either."""
    import builtins
    import socket

    def _forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("normalize_icon reached for the filesystem or the network")

    monkeypatch.setattr(builtins, "open", _forbidden)
    monkeypatch.setattr(socket, "socket", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)

    assert normalize_icon(_png((64, 64))).width == 64
    _rejects(b"<svg/>" + b"\x00" * 40, "ICON_UNSUPPORTED_FORMAT")


def test_no_process_wide_decoder_state_is_mutated() -> None:
    """Neither `Image.MAX_IMAGE_PIXELS` nor the warning filters are touched: both
    are process-wide, so a concurrent upload would see them half-applied. The
    header check, not a filter, is what refuses an oversized image."""
    before_pixels, before_filters = Image.MAX_IMAGE_PIXELS, list(warnings.filters)
    _rejects(_png_claiming_size(10_000, 10_000), "ICON_DIMENSIONS_EXCEEDED")
    normalize_icon(_png((32, 32)))
    assert Image.MAX_IMAGE_PIXELS == before_pixels
    assert list(warnings.filters) == before_filters


def test_overlapping_calls_leave_the_warning_filters_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two calls held *deliberately* overlapping inside the decode region.

    A sequential before/after check cannot see the bug this guards, and neither
    can a plain barrier: a per-call `catch_warnings` leaks only in one specific
    interleaving — the call that entered *first* also exits first, so the second
    call's saved snapshot already contains the first call's filter and restoring
    it puts that filter back permanently. The three sync points below pin exactly
    that order instead of racing for it.
    """
    before = list(warnings.filters)
    first_in, second_in, first_out = (threading.Event() for _ in range(3))
    real_frames, real_mode = icons._check_single_frame, icons._output_mode
    real_frombytes = Image.frombytes
    is_second = threading.local()

    def ordered_frames(image: Image.Image) -> None:
        """Entry into the decode region. The first call in waits for the second."""
        if getattr(is_second, "yes", False):
            second_in.set()
        else:
            first_in.set()
            assert second_in.wait(30), "the second call never entered the region"
        return real_frames(image)

    def ordered_mode(image: Image.Image) -> str:
        """Still inside the region: the second call waits for the first to leave."""
        if getattr(is_second, "yes", False):
            assert first_out.wait(30), "the first call never left the region"
        return real_mode(image)

    def marking_frombytes(*args: object, **kwargs: object) -> Image.Image:
        """The first statement *after* the region — reaching it means it was left."""
        first_out.set()
        return real_frombytes(*args, **kwargs)

    monkeypatch.setattr(icons, "_check_single_frame", ordered_frames)
    monkeypatch.setattr(icons, "_output_mode", ordered_mode)
    monkeypatch.setattr(Image, "frombytes", marking_frombytes)

    raw = _png((48, 48))

    def second_call() -> NormalizedIcon:
        # Entering only once the first call is already inside pins the order that
        # leaks: the *inner* scope is the one holding the polluted snapshot.
        is_second.yes = True
        assert first_in.wait(30), "the first call never entered the region"
        return normalize_icon(raw)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(second_call), pool.submit(normalize_icon, raw)]
        assert [done.result(timeout=60).width for done in pending] == [48, 48]

    assert list(warnings.filters) == before
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warnings.warn("probe", Image.DecompressionBombWarning, stacklevel=1)
    assert len(caught) == 1


# --------------------------------------------------------------------------- #
# 3. Storage. SQLite by default, PostgreSQL with SIGMA_TEST_PG_URL set — the
# `db_engine` fixture in conftest decides, so both dialects run the same tests.
# --------------------------------------------------------------------------- #


@pytest.fixture
def db(db_engine: Engine) -> Iterator[Session]:
    with Session(db_engine) as session:
        yield session


@pytest.fixture
def world(db: Session) -> dict[str, int]:
    """A committed project and two accounts to hang icons off."""
    uploader = User(
        username="w5-icon-uploader", display_name="Uploader",
        password_hash=SYNTHETIC_HASH, role="manager",
    )
    other = User(
        username="w5-icon-other", display_name="Other",
        password_hash=SYNTHETIC_HASH, role="manager",
    )
    db.add_all([uploader, other])
    db.flush()
    project = DeliveryProject(
        slug="w5-icon-project", name="W5 Icon Project", created_by_user_id=uploader.id
    )
    second = DeliveryProject(
        slug="w5-icon-project-2", name="W5 Icon Project 2", created_by_user_id=uploader.id
    )
    db.add_all([project, second])
    db.commit()
    return {
        "uploader": uploader.id, "other": other.id,
        "project": project.id, "second": second.id,
    }


def test_store_then_load_round_trips_the_exact_bytes(db: Session, world: dict[str, int]) -> None:
    icon = normalize_icon(_png((300, 150)))
    stored = icons.store_icon(db, world["project"], icon, world["uploader"])
    db.commit()

    db.expire_all()
    loaded = icons.load_icon(db, world["project"])

    assert loaded is not None
    assert loaded.project_id == stored.project_id == world["project"]
    assert bytes(loaded.data) == icon.data  # memoryview on some drivers
    assert loaded.sha256 == icon.sha256
    assert loaded.content_type == "image/png"
    assert (loaded.width, loaded.height) == (icon.width, icon.height) == (256, 128)
    assert loaded.byte_size == len(icon.data) > 0
    assert loaded.version == 1
    assert loaded.uploaded_by_user_id == world["uploader"]
    assert loaded.created_at is not None and loaded.updated_at is not None
    # The round trip survives a real decode, which `data` being a BLOB/BYTEA
    # rather than text is what makes true.
    with Image.open(io.BytesIO(bytes(loaded.data))) as out:
        assert out.format == "PNG" and out.size == (256, 128)


def test_load_icon_returns_none_for_a_project_without_one(
    db: Session, world: dict[str, int]
) -> None:
    assert icons.load_icon(db, world["project"]) is None
    assert icons.load_icon(db, 10_000_000) is None


def test_replacing_an_icon_bumps_the_version_and_keeps_one_row(
    db: Session, world: dict[str, int]
) -> None:
    first = normalize_icon(_png((300, 150)))
    row = icons.store_icon(db, world["project"], first, world["uploader"])
    db.commit()
    created_at = row.created_at

    second = normalize_icon(_jpeg((64, 64)))
    assert second.sha256 != first.sha256
    replaced = icons.store_icon(db, world["project"], second, world["other"])
    db.commit()

    # Same row, not a second one: `project_id` is the PK, and `created_at`
    # below plus the row count are what prove the write was an UPDATE.
    assert replaced.project_id == world["project"]
    assert replaced.version == 2
    assert bytes(replaced.data) == second.data
    assert replaced.sha256 == second.sha256
    assert (replaced.width, replaced.height) == (64, 64)
    assert replaced.byte_size == len(second.data)
    assert replaced.uploaded_by_user_id == world["other"]
    assert replaced.created_at == created_at, "created_at still means 'first icon'"
    assert db.query(DeliveryProjectIcon).count() == 1

    third = icons.store_icon(db, world["project"], normalize_icon(_webp((20, 20))), world["uploader"])
    db.commit()
    assert third.version == 3


def test_each_project_has_its_own_icon(db: Session, world: dict[str, int]) -> None:
    a = normalize_icon(_png((64, 32)))
    b = normalize_icon(_png((32, 64)))
    icons.store_icon(db, world["project"], a, world["uploader"])
    icons.store_icon(db, world["second"], b, world["uploader"])
    db.commit()

    assert icons.load_icon(db, world["project"]).sha256 == a.sha256
    assert icons.load_icon(db, world["second"]).sha256 == b.sha256
    assert db.query(DeliveryProjectIcon).count() == 2


def test_delete_icon_reports_whether_there_was_one(
    db: Session, world: dict[str, int]
) -> None:
    assert icons.delete_icon(db, world["project"]) is False

    icons.store_icon(db, world["project"], normalize_icon(_png((32, 32))), world["uploader"])
    db.commit()

    assert icons.delete_icon(db, world["project"]) is True
    db.commit()
    assert icons.load_icon(db, world["project"]) is None
    assert icons.delete_icon(db, world["project"]) is False


def test_storing_after_a_delete_starts_the_version_over(
    db: Session, world: dict[str, int]
) -> None:
    """The row is the version's home, so a deleted icon's history goes with it.
    Stated as a test because the alternative — a surviving counter — would be a
    deliberate design, not an accident."""
    icons.store_icon(db, world["project"], normalize_icon(_png((32, 32))), world["uploader"])
    db.commit()
    icons.delete_icon(db, world["project"])
    db.commit()

    fresh = icons.store_icon(db, world["project"], normalize_icon(_png((48, 48))), world["uploader"])
    db.commit()
    assert fresh.version == 1


@pytest.mark.parametrize("operation", ["store", "replace", "delete", "load"])
def test_no_storage_helper_commits(
    db: Session, world: dict[str, int], monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """These run inside the route's transaction, which also writes the audit row,
    the idempotency receipt and the project version bump. A commit in here would
    publish half a write — and make the route's rollback a lie.
    """
    icon = normalize_icon(_png((64, 64)))
    if operation in ("replace", "delete"):
        icons.store_icon(db, world["project"], icon, world["uploader"])
        db.commit()

    commits: list[int] = []
    monkeypatch.setattr(
        Session, "commit", lambda self: commits.append(1), raising=True
    )

    if operation == "load":
        icons.load_icon(db, world["project"])
    elif operation == "delete":
        assert icons.delete_icon(db, world["project"]) is True
    else:
        icons.store_icon(db, world["project"], normalize_icon(_jpeg((48, 48))), world["other"])

    assert commits == []


def test_an_uncommitted_store_is_rolled_back_with_the_caller(
    db_engine: Engine, world: dict[str, int]
) -> None:
    """Flushed, not committed: a second session must not see the row until the
    caller commits, and must never see it after a rollback."""
    icon = normalize_icon(_png((64, 64)))
    with Session(db_engine) as writer:
        icons.store_icon(writer, world["project"], icon, world["uploader"])
        # Flushed, so the writer itself can read it back.
        assert icons.load_icon(writer, world["project"]) is not None
        writer.rollback()
        assert icons.load_icon(writer, world["project"]) is None

    with Session(db_engine) as reader:
        assert icons.load_icon(reader, world["project"]) is None


def test_an_uncommitted_delete_is_rolled_back_with_the_caller(
    db_engine: Engine, world: dict[str, int]
) -> None:
    icon = normalize_icon(_png((64, 64)))
    with Session(db_engine) as setup:
        icons.store_icon(setup, world["project"], icon, world["uploader"])
        setup.commit()

    with Session(db_engine) as writer:
        assert icons.delete_icon(writer, world["project"]) is True
        writer.rollback()

    with Session(db_engine) as reader:
        row = icons.load_icon(reader, world["project"])
        assert row is not None and row.sha256 == icon.sha256


def test_deleting_the_project_takes_its_icon_with_it(
    db: Session, world: dict[str, int]
) -> None:
    """ON DELETE CASCADE on `project_id`: an icon must not outlive its project.
    (Enforced by PostgreSQL; on SQLite it needs `PRAGMA foreign_keys`, which the
    app turns on — this asserts the declared behaviour where it is live.)"""
    icons.store_icon(db, world["project"], normalize_icon(_png((32, 32))), world["uploader"])
    db.commit()

    if db.bind.dialect.name != "postgresql":
        pytest.skip("SQLite enforces this only with PRAGMA foreign_keys on")

    db.execute(
        DeliveryProject.__table__.delete().where(DeliveryProject.id == world["project"])
    )
    db.commit()
    assert icons.load_icon(db, world["project"]) is None


# --------------------------------------------------------------------------- #
# 4. The deletion guard. An icon upload is delivery history like any other, so
# the uploader must not be hard-deletable — on either engine.
# --------------------------------------------------------------------------- #


def test_an_icon_upload_alone_blocks_deleting_the_uploader(env) -> None:
    """`uploaded_by_user_id` is `ON DELETE RESTRICT`, which SQLite does not enforce
    and PostgreSQL turns into an uncaught `IntegrityError`, so the refusal has to
    come from `delivery_history_references`.

    The uploader holds *no other* history: the project is `admin`'s and `manager`
    is not a member of it, so a single reference coming back is the whole proof.
    """
    client, db, settings = env
    project_id = make_project(client, settings, "admin")["id"]
    uploader = user_id(db, "manager")
    icons.store_icon(db, project_id, normalize_icon(_png((40, 40))), uploader)
    db.commit()

    body = envelope(
        client.delete(f"/api/v1/users/{uploader}", headers=headers(settings, "admin")),
        409,
        code="USER_HAS_DELIVERY_HISTORY",
    )
    assert body["error"]["details"]["references"] == [
        "delivery_project_icon.uploaded_by_user_id"
    ]

    db.expire_all()
    assert db.get(User, uploader) is not None
    assert icons.load_icon(db, project_id) is not None


# --------------------------------------------------------------------------- #
# 5. The migration, on PostgreSQL only (env.py refuses any other URL).
# --------------------------------------------------------------------------- #

ICON_FK_ONDELETE = {"project_id": "CASCADE", "uploaded_by_user_id": "RESTRICT"}


@pytest.fixture
def migration_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A throwaway database this test migrates by hand, revision by revision.

    Separate from conftest's session-scoped database, which is already at head
    and shared: the point here is to stand at `0003_delivery_core` with delivery
    rows in place and walk forwards and back.
    """
    __tracebackhide__ = True
    with throwaway_database() as url:
        monkeypatch.setenv("SIGMA_DATABASE_URL", url.render_as_string(hide_password=False))
        yield url


def _delivery_rows(engine: Engine) -> list[tuple[object, ...]]:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT id, slug, name, status, version, write_seq, created_at"
                " FROM delivery_projects ORDER BY id"
            )
        ).all()


@requires_pg
def test_pg_upgrade_downgrade_upgrade_preserves_existing_delivery_rows(
    migration_url: URL,
) -> None:
    """0004 adds a table beside `delivery_projects` and must not disturb it.

    The full-base downgrade in `test_alembic_baseline.py` cannot show this — it
    drops everything — so the database stops at `0003_delivery_core`, takes a
    project row, and that row has to be byte-identical on the other side of
    up → down → up.
    """
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, W4_REVISION)

    engine = create_engine(migration_url)
    try:
        assert "delivery_project_icons" not in set(inspect(engine).get_table_names())
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (username, display_name, password_hash, role,"
                    " active, must_change_password, created_at, updated_at)"
                    " VALUES ('w5-pre', 'Pre W5', :hash, 'admin', true, false, now(), now())"
                ),
                {"hash": SYNTHETIC_HASH},
            )
            conn.execute(
                text(
                    "INSERT INTO delivery_projects (slug, name, description, status,"
                    " created_by_user_id, version, write_seq, created_at, updated_at)"
                    " VALUES ('pre-w5', 'Pre W5 Project', '', 'active', 1, 3, 7,"
                    " '2026-02-01T00:00:00+00:00', '2026-02-02T00:00:00+00:00')"
                )
            )
        original = _delivery_rows(engine)
        assert len(original) == 1 and original[0][1] == "pre-w5"

        # Forward: the new table appears, the existing project is untouched.
        alembic_command.upgrade(config, W5_REVISION)
        assert "delivery_project_icons" in set(inspect(engine).get_table_names())
        assert _delivery_rows(engine) == original

        # The icon row inserts and reads back as real binary, not as text.
        icon = normalize_icon(_png((300, 300)))
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO delivery_project_icons (project_id, content_type, data,"
                    " sha256, width, height, byte_size, version, uploaded_by_user_id,"
                    " created_at, updated_at)"
                    " VALUES (1, 'image/png', :data, :sha, :w, :h, :size, 1, 1, now(), now())"
                ),
                {
                    "data": icon.data, "sha": icon.sha256,
                    "w": icon.width, "h": icon.height, "size": len(icon.data),
                },
            )
        with engine.connect() as conn:
            (blob,) = conn.execute(text("SELECT data FROM delivery_project_icons")).one()
        assert bytes(blob) == icon.data

        # Back: only the new table goes. The project row and its icon-less
        # schema are exactly what 0003 left.
        alembic_command.downgrade(config, W4_REVISION)
        assert "delivery_project_icons" not in set(inspect(engine).get_table_names())
        assert _delivery_rows(engine) == original

        # Forward again: a downgraded database is upgradeable, which is the
        # property a one-way migration quietly loses.
        alembic_command.upgrade(config, W5_REVISION)
        assert "delivery_project_icons" in set(inspect(engine).get_table_names())
        assert _delivery_rows(engine) == original
        # ...and the icon rows went with the drop, rather than surviving as
        # orphans a second upgrade would resurrect.
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT count(*) FROM delivery_project_icons")
            ).scalar_one() == 0
    finally:
        engine.dispose()


@requires_pg
def test_pg_icon_table_carries_the_constraints_and_indexes_the_model_declares(
    migration_url: URL,
) -> None:
    """`compare_metadata` — the drift gate in `test_alembic_baseline.py` — is
    blind to CHECK constraints and to FK `ON DELETE`, which is most of what the
    icon contract actually specifies. Read them back off the server instead."""
    alembic_command.upgrade(Config(ALEMBIC_INI), "head")

    engine = create_engine(migration_url)
    try:
        inspector = inspect(engine)

        # Every named CHECK the model declares exists on the server.
        declared = {
            constraint.name
            for constraint in DeliveryProjectIcon.__table__.constraints
            if isinstance(constraint, CheckConstraint) and constraint.name is not None
        }
        actual = {c["name"] for c in inspector.get_check_constraints("delivery_project_icons")}
        assert declared <= actual, sorted(declared - actual)

        # One icon per project, structurally: `project_id` is the whole PK, and
        # no separate UNIQUE duplicates it.
        assert inspector.get_pk_constraint("delivery_project_icons")[
            "constrained_columns"
        ] == ["project_id"]
        assert inspector.get_unique_constraints("delivery_project_icons") == []

        # The uploader FK is indexed; the project FK is covered by the PK.
        indexes = {
            ix["name"]: ix["column_names"]
            for ix in inspector.get_indexes("delivery_project_icons")
        }
        assert indexes["ix_delivery_project_icons_uploaded_by"] == ["uploaded_by_user_id"]

        # ON DELETE: an icon dies with its project, and blocks deleting the
        # account that uploaded it.
        for fk in inspector.get_foreign_keys("delivery_project_icons"):
            (column,) = fk["constrained_columns"]
            assert (fk.get("options") or {}).get("ondelete", "").upper() == (
                ICON_FK_ONDELETE[column]
            ), column

        # `data` is really binary, and both timestamps are timezone-aware.
        columns = {c["name"]: c for c in inspector.get_columns("delivery_project_icons")}
        assert isinstance(columns["data"]["type"], LargeBinary)
        assert columns["data"]["nullable"] is False
        for name in ("created_at", "updated_at"):
            assert getattr(columns[name]["type"], "timezone", False) is True, name
    finally:
        engine.dispose()


@requires_pg
def test_pg_restrict_blocks_deleting_the_account_that_uploaded_an_icon(
    db: Session, world: dict[str, int]
) -> None:
    """Hard-deleted accounts are this app's model, so every historical person
    reference is RESTRICT. An icon is no exception: dropping the uploader must
    not silently erase a project's icon."""
    icons.store_icon(db, world["project"], normalize_icon(_png((32, 32))), world["other"])
    db.commit()

    with pytest.raises(IntegrityError) as excinfo:
        db.execute(User.__table__.delete().where(User.id == world["other"]))
        db.commit()
    db.rollback()
    assert excinfo.value.orig.sqlstate == "23503"  # foreign_key_violation
    assert icons.load_icon(db, world["project"]) is not None
