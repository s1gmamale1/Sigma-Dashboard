"""W6 documents: the validation, sanitization and export-serialization seam.

Covers the Donatello half of the W6 test plan — rows **5** (the 23 fixture
cases over 22 files), **5b** (the icon lane is untouched by §4.3's new
parameters), **5c** (the PDF scan is bounded by its two numbers, asserted with
`tracemalloc` rather than a clock), the module half of **5d** (text is
byte-exact) and row **15**'s hostile upload names driven through
`validate_upload`.

Nothing here touches a database, a socket or the filesystem except the one test
that asks the fixture module to write its files into a pytest `tmp_path`.
`read_revision_content`'s database behaviour lives in
`test_document_storage_db.py`, which runs once the W6 tables land.

Every fixture is generated in code and is synthetic by construction; the single
list of row 5's cases lives in `_w6_document_fixtures.py` and is not restated.
"""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import random
import tempfile
import tracemalloc
import zipfile
import zlib
from dataclasses import fields
from pathlib import Path

import pytest

from backend.app import document_storage as storage
from backend.app import icons
from backend.app.document_storage import (
    DocumentContentMissing,
    DocumentRejected,
    ExportEntry,
    StoredDocument,
    archive_member_name,
    build_export_zip,
    normalize_filename,
    normalize_media_type,
    read_revision_content,
    serialize_manifest,
    validate_upload,
)
from backend.tests import _w6_document_fixtures as fixtures

PDF_CAP = storage.MAX_INPUT_BYTES["application/pdf"]


def _rejects(raw: bytes, declared: str, filename: str = "fixture.bin") -> DocumentRejected:
    """`validate_upload` must refuse, and the refusal is returned for inspection."""
    __tracebackhide__ = True
    with pytest.raises(DocumentRejected) as caught:
        validate_upload(raw, declared, filename)
    return caught.value


# --------------------------------------------------------------------------- #
# §4.4 — the interface Leonardo calls.
# --------------------------------------------------------------------------- #


def test_the_module_publishes_exactly_the_section_4_4_interface() -> None:
    """The seam is frozen: Leonardo's router is written against these names."""
    assert storage.DECLARED_MEDIA_TYPES == {
        "text/plain",
        "text/markdown",
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
    }
    assert storage.MAX_INPUT_BYTES == {
        "text/plain": 1_048_576,
        "text/markdown": 1_048_576,
        "application/pdf": 20_971_520,
        "image/png": 10_485_760,
        "image/jpeg": 10_485_760,
        "image/webp": 10_485_760,
    }
    # Keyed by the six *declared* types, not the four stored ones: a client
    # validates what it is about to send (§5.0's `meta.limits`).
    assert set(storage.MAX_INPUT_BYTES) == storage.DECLARED_MEDIA_TYPES
    assert storage.MAX_STORED_BYTES == 20_971_520
    assert [field.name for field in fields(StoredDocument)] == [
        "data",
        "content_type",
        "size_bytes",
        "sha256",
        "filename",
    ]
    signatures = {
        "normalize_media_type": "(declared: 'str') -> 'str'",
        "normalize_filename": "(raw: 'str') -> 'str'",
        "validate_upload": "(raw: 'bytes', declared_type: 'str', filename: 'str')"
        " -> 'StoredDocument'",
    }
    for name, expected in signatures.items():
        assert str(inspect.signature(getattr(storage, name))) == expected, name
    assert list(inspect.signature(read_revision_content).parameters) == [
        "session",
        "revision_id",
    ]
    assert list(inspect.signature(build_export_zip).parameters) == [
        "entries",
        "manifest",
        "spool",
    ]
    assert list(inspect.signature(archive_member_name).parameters) == [
        "filename",
        "revision_no",
        "taken",
    ]


def test_stored_types_are_four_of_the_six_declared_ones() -> None:
    """Six declared, four stored: every image family stores as PNG (§4.1)."""
    assert storage.STORED_MEDIA_TYPES == {
        "text/plain",
        "text/markdown",
        "application/pdf",
        "image/png",
    }
    assert storage.STORED_MEDIA_TYPES < storage.DECLARED_MEDIA_TYPES
    assert set(storage.EXTENSIONS) == storage.STORED_MEDIA_TYPES
    assert storage.EXTENSIONS == {
        "image/png": ".png",
        "application/pdf": ".pdf",
        "text/plain": ".txt",
        "text/markdown": ".md",
    }


# --------------------------------------------------------------------------- #
# Test row 5 — the validation fixtures.
# --------------------------------------------------------------------------- #


def test_row_5_is_twenty_three_cases_over_twenty_two_files() -> None:
    """The arithmetic the row states: the polyglot is driven under two types."""
    assert len(fixtures.CASES) == 23
    assert len(fixtures.FILES) == 22
    duplicated = [case for case in fixtures.CASES if case.name == "polyglot-png-zip.png"]
    assert {case.declared_type for case in duplicated} == {"image/png", "application/pdf"}


@pytest.mark.parametrize(
    "case",
    fixtures.CASES,
    ids=[f"{case.name}-as-{case.declared_type}" for case in fixtures.CASES],
)
def test_row_5_fixture_cases(case: fixtures.DocumentCase) -> None:
    """Each fixture answers the exact status, code and `details` of §11.

    `validate_upload` raises `DocumentRejected` for every refusal, so the code
    asserted here is the §11 `details.reason` for the 422 rows and the §11
    `error.code` itself for the three that are not 422.
    """
    raw = case.build()
    if case.status == 201:
        stored = validate_upload(raw, case.declared_type, case.name)
        assert stored.content_type == case.stored_content_type
        assert stored.filename == case.stored_filename
        assert stored.size_bytes == len(stored.data)
        assert stored.sha256 == hashlib.sha256(stored.data).hexdigest()
        return
    rejection = _rejects(raw, case.declared_type, case.name)
    assert rejection.code == case.rejection_code
    assert rejection.details == dict(case.details)
    assert (rejection.code in storage.REJECTION_REASONS) == (case.status == 422)


def test_the_accepted_polyglot_stores_none_of_its_zip_trailer() -> None:
    """The re-encode rebuilds from raw pixel data, so the appended archive is
    gone by construction rather than by a strip list."""
    raw = fixtures.polyglot_png_zip()
    assert b"PK\x05\x06" in raw, "fixture: a real ZIP end-of-central-directory"
    stored = validate_upload(raw, "image/png", "polyglot-png-zip.png")
    assert b"PK\x05\x06" not in stored.data
    assert b"PK\x03\x04" not in stored.data
    assert stored.content_type == "image/png"


def test_a_single_frame_webp_stores_as_png_with_a_png_name() -> None:
    stored = validate_upload(fixtures.webp(), "image/webp", "diagram.webp")
    assert (stored.content_type, stored.filename) == ("image/png", "diagram.png")
    assert stored.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_every_document_rejected_reason_is_reachable() -> None:
    """All 11 of §11's reasons, and nothing outside the published set.

    Row 5 drives 10 of them; `IMAGE_DECODE_FAILED` is the one §11 names that the
    row's file list does not, so it is driven here rather than added to a frozen
    list.
    """
    seen = {
        case.rejection_code
        for case in fixtures.CASES
        if case.rejection_code in storage.REJECTION_REASONS
    }
    seen.add(_rejects(b"\x00" * 200, "image/png").code)
    assert seen == storage.REJECTION_REASONS
    assert storage.REJECTION_REASONS.isdisjoint(storage.NON_REJECTION_CODES)
    assert len(storage.REJECTION_REASONS) == 11
    assert len(storage.NON_REJECTION_CODES) == 3


def test_fixture_files_are_written_to_the_caller_given_directory(tmp_path: Path) -> None:
    """§12.1: the rejection fixtures ship as files for the E2E to upload, and
    the directory is always the caller's — no host-local path anywhere."""
    written = fixtures.write_fixture_files(tmp_path)
    assert set(written) == {name for name, _build in fixtures.FILES}
    for name, path in written.items():
        assert Path(path).parent == tmp_path
        assert Path(path).read_bytes() == dict(fixtures.FILES)[name]()


# --------------------------------------------------------------------------- #
# `details` — the allowlist, and what it may never carry.
# --------------------------------------------------------------------------- #


def test_details_carry_only_allowlisted_keys() -> None:
    """Every refusal row 5 can produce, checked against §4.4's allowlist."""
    for case in fixtures.CASES:
        if case.status == 201:
            continue
        rejection = _rejects(case.build(), case.declared_type, case.name)
        assert set(rejection.details) <= storage.DETAIL_KEYS, case.name


def test_details_name_the_limit_never_a_measurement_of_the_payload() -> None:
    """§11's rule, driven on the two cases where both numbers exist.

    An oversized text file carries the *cap*, not its own length; an oversized
    image carries the stored cap, not the size of the PNG that was refused.
    """
    oversized = fixtures.oversized_text()
    rejection = _rejects(oversized, "text/plain")
    assert rejection.details == {"max_bytes": storage.MAX_INPUT_BYTES["text/plain"]}
    assert len(oversized) not in rejection.details.values()

    rejection = _rejects(fixtures.photographic_jpeg(), "image/jpeg")
    assert rejection.details == {"max_bytes": storage.MAX_STORED_BYTES}


def test_pdf_uninspectable_always_carries_both_inflate_bounds() -> None:
    """§11: "details carries max_inflated_bytes and max_inflate_ratio" — both,
    for every cause, so a caller never has to guess which bound was hit."""
    causes = (
        fixtures.pdf_objstm_not_flate(),
        fixtures.pdf_inflate_bomb(),
        fixtures.pdf_document(
            fixtures.pdf_stream_object(1, b"/Filter/FlateDecode", b"\x78\x9cnot-a-zlib-stream")
        ),
    )
    for raw in causes:
        rejection = _rejects(raw, "application/pdf")
        assert rejection.code == "PDF_UNINSPECTABLE"
        assert rejection.details == {
            "max_inflated_bytes": 52_428_800,
            "max_inflate_ratio": 100,
        }


def test_pdf_active_content_names_the_key_class_without_its_slash() -> None:
    for raw, expected in (
        (fixtures.pdf_with_javascript(), "JavaScript"),
        (fixtures.pdf_with_launch(), "Launch"),
        (fixtures.pdf_document(b"1 0 obj<</Type/EmbeddedFile>>endobj"), "EmbeddedFile"),
        (fixtures.pdf_document(b"1 0 obj<</AA 2 0 R>>endobj"), "AA"),
    ):
        rejection = _rejects(raw, "application/pdf")
        assert rejection.code == "PDF_ACTIVE_CONTENT"
        assert rejection.details == {"found": expected}
        assert "/" not in str(rejection.details["found"])


def test_document_rejected_refuses_a_detail_key_outside_the_allowlist() -> None:
    """A non-allowlisted key is a bug in the validator, not a refusal: it raises
    out of the constructor rather than reaching a response body."""
    with pytest.raises(ValueError, match="allowlisted"):
        DocumentRejected("EMPTY_FILE", filename="secret.pdf")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="allowlisted"):
        DocumentRejected("PDF_MALFORMED", decoder_message="zlib said no")  # type: ignore[arg-type]


def test_rejection_messages_are_fixed_and_quote_neither_decoder_nor_payload() -> None:
    """The message is rendered to end users and written to logs, so it must be
    one of this module's own fixed strings (the `icons` precedent)."""
    exercised: set[str] = set()
    for case in fixtures.CASES:
        if case.status == 201:
            continue
        rejection = _rejects(case.build(), case.declared_type, case.name)
        message = str(rejection)
        assert message in storage._MESSAGES.values()
        for forbidden in ("Traceback", "PIL", "Pillow", "zlib", "0x", case.name):
            assert forbidden not in message, (case.name, forbidden)
        assert rejection.__cause__ is None, "a chained exception leaks its own text"
        exercised.add(rejection.code)
    exercised.add(_rejects(b"\x00" * 200, "image/png").code)
    exercised.add(_rejects(b"x", "application/zip").code)
    assert exercised == set(storage._MESSAGES), "every contract code must be exercised"


# --------------------------------------------------------------------------- #
# Test row 5b — the icon lane is untouched (§4.3).
# --------------------------------------------------------------------------- #


def test_normalize_icon_defaults_still_reject_at_two_mib() -> None:
    with pytest.raises(icons.IconRejected) as caught:
        icons.normalize_icon(b"\x00" * (icons.MAX_INPUT_BYTES + 1))
    assert caught.value.code == "ICON_TOO_LARGE"
    assert icons.MAX_INPUT_BYTES == 2 * 1024 * 1024


def test_normalize_icon_defaults_still_fit_256_px() -> None:
    normalized = icons.normalize_icon(fixtures.png((600, 400)))
    assert max(normalized.width, normalized.height) == icons.TARGET_SIDE == 256
    assert (normalized.width, normalized.height) == (256, 171)


def test_normalize_icon_with_defaults_can_never_raise_output_too_large() -> None:
    """`icon_routes.py` maps an unknown code to a bare 422, so the new code must
    be unreachable on the icon route. It fires only when a caller opts in by
    passing `max_output_bytes`, which the icon route never does."""
    source = icons.MAX_INPUT_BYTES  # the largest input the defaults will take
    assert source == 2 * 1024 * 1024
    for raw in (fixtures.png((640, 480)), fixtures.jpeg((640, 480)), fixtures.webp((640, 480))):
        assert len(raw) <= source
        assert icons.normalize_icon(raw).content_type == "image/png"
    # The same bytes, with the document arguments and an absurdly small bound.
    with pytest.raises(icons.IconRejected) as caught:
        icons.normalize_icon(fixtures.png((640, 480)), target_side=None, max_output_bytes=1)
    assert caught.value.code == "ICON_OUTPUT_TOO_LARGE"


def test_the_icon_message_mapping_is_unchanged_and_the_new_code_is_separate() -> None:
    """`test_w5_icons.py` asserts every key of `_MESSAGES` is exercised by a
    default-argument call; `ICON_OUTPUT_TOO_LARGE` cannot be, so it lives in its
    own mapping and still gets a fixed message rather than the fallback."""
    assert set(icons._MESSAGES) == {
        "ICON_EMPTY",
        "ICON_TOO_LARGE",
        "ICON_UNSUPPORTED_FORMAT",
        "ICON_INVALID_IMAGE",
        "ICON_DIMENSIONS_EXCEEDED",
        "ICON_ANIMATED",
    }
    assert set(icons._OPT_IN_MESSAGES) == {"ICON_OUTPUT_TOO_LARGE"}
    assert str(icons.IconRejected("ICON_OUTPUT_TOO_LARGE")) == (
        icons._OPT_IN_MESSAGES["ICON_OUTPUT_TOO_LARGE"]
    )
    assert str(icons.IconRejected("ICON_OUTPUT_TOO_LARGE")) != icons._FALLBACK_MESSAGE


def test_target_side_none_re_encodes_without_downscaling() -> None:
    """What documents pass: the image keeps its own dimensions, and its metadata
    is still gone, because the output is rebuilt from raw pixel data."""
    normalized = icons.normalize_icon(
        fixtures.png((600, 400)), target_side=None, max_output_bytes=storage.MAX_STORED_BYTES
    )
    assert (normalized.width, normalized.height) == (600, 400)
    assert icons.MAX_SOURCE_SIDE == 4096 and icons.MAX_SOURCE_PIXELS == 16_000_000


# --------------------------------------------------------------------------- #
# Test row 5c — the PDF scan is bounded by its two numbers.
# --------------------------------------------------------------------------- #


def _many_tiny_objects() -> bytes:
    """A PDF just inside the 20 MiB cap holding 770 000 tiny indirect objects.

    "A million tiny objects" at this object shape does not fit in 20 MiB (~27
    bytes each), so the fixture is as many as the cap allows: 1.54 million name
    tokens, which is what the scan has to walk without building a graph.
    """
    body = b"\n".join(b"%d 0 obj<</T/P>>endobj" % number for number in range(1, 770_001))
    return fixtures.pdf_document(body)


def _deeply_nested_streams() -> bytes:
    """~19 MiB of FlateDecode streams, each behind a 200-deep dictionary.

    The nesting is what the dictionary tokenizer has to survive iteratively; the
    bodies are stored blocks, so the file is ~19 MiB on disk *and* inflates to
    ~19 MiB, each stream at about 1:1 and far inside the 100:1 ratio. Stored
    rather than compressed because a stream body this large made of compressed
    noise trips §4.2 step 2 on its own bytes (`fixtures.name_clean`).
    """
    nested = b"/DecodeParms" + b"<</N" * 200 + b" 1" + b">>" * 200
    body = fixtures.flate_stored_stream(1 << 19)
    return fixtures.pdf_document(
        b"\n".join(
            fixtures.pdf_stream_object(number, b"/Filter/FlateDecode" + nested, body)
            for number in range(1, 39)
        )
    )


def test_the_pdf_scan_allocates_no_object_graph_on_its_costly_inputs() -> None:
    """Row 5c, asserted by `tracemalloc` rather than by a clock.

    One pass over both costly inputs: peak Python allocation while scanning must
    stay well inside a constant factor of `20 MiB + 50 MiB`, which it can only do
    if the scan holds neither an object graph nor the whole inflated output.
    Both files are built *before* the trace starts, so what is measured is the
    scan's own allocation and not the fixture's.
    """
    many = _many_tiny_objects()
    nested = _deeply_nested_streams()
    assert len(many) <= PDF_CAP and len(nested) <= PDF_CAP
    assert many.count(b"obj") >= 770_000, "fixture: a million-ish tiny objects"

    bound = PDF_CAP + storage.PDF_MAX_INFLATED_BYTES
    tracemalloc.start()
    try:
        validate_upload(many, "application/pdf", "many.pdf")
        validate_upload(nested, "application/pdf", "nested.pdf")
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # Measured at ~2.3 MiB; the assertion is deliberately loose, because what it
    # has to exclude is a graph or a 50 MiB buffer, not a few megabytes of slack.
    assert peak < bound // 4, f"peak {peak} bytes is not a bounded scan"


def test_total_inflated_output_is_bounded_across_a_file_of_many_streams() -> None:
    """60 x 1 MiB of inflated output, each stream inside 100:1, stops at the
    50 MiB budget and answers `PDF_UNINSPECTABLE` (row 5c)."""
    body = fixtures.pdf_ratio_safe_stream(1 << 20, 48)
    assert (1 << 20) / len(body) < storage.PDF_MAX_INFLATE_RATIO, "each stream is inside the ratio"
    raw = fixtures.pdf_document(
        b"\n".join(
            fixtures.pdf_stream_object(number, b"/Filter/FlateDecode", body)
            for number in range(1, 61)
        )
    )
    assert 60 * (1 << 20) > storage.PDF_MAX_INFLATED_BYTES, "fixture: past the budget"
    rejection = _rejects(raw, "application/pdf")
    assert rejection.code == "PDF_UNINSPECTABLE"


def test_the_ratio_bound_trips_per_stream_independently_of_the_total() -> None:
    """One stream of a few KiB inflating to 1 MiB is over 100:1 while the file's
    total inflated output is nowhere near 50 MiB (row 5c)."""
    compressed = zlib.compress(b"B" * (1 << 20), 9)
    assert (1 << 20) // len(compressed) > storage.PDF_MAX_INFLATE_RATIO
    assert (1 << 20) < storage.PDF_MAX_INFLATED_BYTES
    raw = fixtures.pdf_document(
        fixtures.pdf_stream_object(1, b"/Filter/FlateDecode", compressed)
    )
    assert _rejects(raw, "application/pdf").code == "PDF_UNINSPECTABLE"


# The exact 100:1 boundary, the 50 MiB boundary and the rule that padding after
# the deflate data is not compression live in `test_document_storage_pdf_scan.py`
# with the rest of the fail-closed cases: all three are properties of the
# denominator, and one address for them beats two.


@pytest.mark.parametrize(
    ("label", "dictionary"),
    [
        ("absent", b"/Type/ObjStm/N 1"),
        ("other", b"/Type/ObjStm/Filter/LZWDecode"),
        ("chain", b"/Type/ObjStm/Filter[/ASCII85Decode/FlateDecode]"),
        ("indirect", b"/Type/ObjStm/Filter 7 0 R"),
    ],
)
def test_an_objstm_this_gate_cannot_inflate_is_refused(label: str, dictionary: bytes) -> None:
    """§4.2 step 5: uninspectable means refused, never "parsed as much as we
    could". Four ways a filter can be something other than plain FlateDecode."""
    raw = fixtures.pdf_document(fixtures.pdf_stream_object(1, dictionary, b"synthetic-opaque"))
    assert _rejects(raw, "application/pdf").code == "PDF_UNINSPECTABLE", label


@pytest.mark.parametrize(
    ("label", "dictionary"),
    [
        ("bare name", b"/Type/ObjStm/N 1/First 6/Filter/FlateDecode"),
        ("single-element array", b"/Type/ObjStm/N 1/First 6/Filter[/FlateDecode]"),
        ("escaped names", b"/Type/ObjStm/N 1/First 6/F#69lter/Flate#44ecode"),
    ],
)
def test_active_content_inside_an_inflatable_objstm_is_found(
    label: str, dictionary: bytes
) -> None:
    """§4.2 step 4: the scan runs over the decoded bytes, so compressing the
    token into an object stream does not hide it."""
    raw = fixtures.pdf_document(
        fixtures.pdf_stream_object(1, dictionary, zlib.compress(b"2 0 <</S/Launch>>", 9))
    )
    rejection = _rejects(raw, "application/pdf")
    assert (rejection.code, rejection.details) == ("PDF_ACTIVE_CONTENT", {"found": "Launch"}), label


def test_forbidden_tokens_match_whole_tokens_only() -> None:
    """`/JavaScripts` is not `/JavaScript` and `/AAPL` is not `/AA`: a substring
    match would refuse benign files for a name that merely starts the same."""
    for token in (b"/JavaScripts", b"/AAPL", b"/JSON", b"/Launcher", b"/XFAB"):
        raw = fixtures.pdf_document(b"1 0 obj<</K " + token + b">>endobj")
        assert validate_upload(raw, "application/pdf", "a.pdf").size_bytes == len(raw), token


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("two non-hex digits", b"1 0 obj<</S/A#zz>>endobj"),
        ("one digit short of an escape", b"1 0 obj<</S/J#6>>endobj"),
        ("a bare # ending a name", b"1 0 obj<</S/A#>>endobj"),
        ("a malformed escape in a key", b"1 0 obj<</A#zz 1>>endobj"),
    ],
)
def test_a_malformed_name_escape_is_a_literal_name_not_a_refusal(label: str, body: bytes) -> None:
    """§4.2 step 2, as ruled: only a well-formed `#xx` decodes. A `#` without two
    hex digits is not an escape at all — it stays the literal bytes it is — so
    the name is simply not one of the watched classes and the file is accepted.
    Real producers write such names (an XMP namespace URI ends in `#`)."""
    raw = fixtures.pdf_document(body)
    assert validate_upload(raw, "application/pdf", "a.pdf").size_bytes == len(raw), label


def test_a_well_formed_escape_still_decodes_beside_a_malformed_one() -> None:
    """The two readings are per escape, not per token: `/J#61va#53cript` is
    `/JavaScript` however the rest of the file is written, and a malformed escape
    next to it does not buy the forbidden name an exemption."""
    for body in (
        b"1 0 obj<</S/J#61va#53cript>>endobj",
        b"1 0 obj<</K/A#zz/S/J#61vaScript>>endobj",
        b"1 0 obj<</S/J#61vaScript/K/A#4>>endobj",
    ):
        rejection = _rejects(fixtures.pdf_document(body), "application/pdf")
        assert (rejection.code, rejection.details) == (
            "PDF_ACTIVE_CONTENT",
            {"found": "JavaScript"},
        ), body


def test_encrypt_is_refused_before_anything_else_is_believed() -> None:
    """A file carrying both `/Encrypt` and `/JavaScript` answers `PDF_ENCRYPTED`:
    an encrypted file cannot be inspected at all, so nothing else it appears to
    contain is trustworthy."""
    raw = fixtures.pdf_document(b"1 0 obj<</S/JavaScript/Encrypt 2 0 R>>endobj")
    assert _rejects(raw, "application/pdf").code == "PDF_ENCRYPTED"


def test_an_xref_stream_pdf_with_no_trailer_keyword_is_accepted() -> None:
    """§4.2 step 1 asks for `%PDF-1.x` and `%%EOF`, not a classic `trailer`:
    xref-stream PDFs — the kind that hold `/ObjStm` at all — have none."""
    raw = (
        b"%PDF-1.5\n1 0 obj\n<</Type/Catalog>>\nendobj\n"
        b"2 0 obj\n<</Type/XRef/W[1 2 1]/Filter/FlateDecode>>\nstream\n"
        + zlib.compress(b"\x01\x00\x09\x00", 9)
        + b"\nendstream\nendobj\nstartxref\n9\n%%EOF\n"
    )
    assert b"trailer" not in raw
    assert validate_upload(raw, "application/pdf", "xref.pdf").content_type == "application/pdf"


@pytest.mark.parametrize(
    "header",
    [b"%PDF-1.0", b"%PDF-1.4", b"%PDF-1.7", b"%PDF-1.9", b"%PDF-2.0"],
)
def test_pdf_header_versions_one_point_zero_through_two_point_zero_are_accepted(
    header: bytes,
) -> None:
    """The ruling accepts 1.0 through 2.0, so every `%PDF-1.<digit>` and `%PDF-2.0`
    passes step 1; `%PDF-2.0` is no longer the deliberate false positive it was."""
    raw = fixtures.pdf_document(b"1 0 obj<</Type/Catalog>>endobj", header=header)
    assert validate_upload(raw, "application/pdf", "v.pdf").content_type == "application/pdf"


@pytest.mark.parametrize(
    "header",
    [
        b"%PDF-0.9",
        b"%PDF-2.1",
        b"%PDF-2.9",
        b"%PDF-3.0",
        b"%PDF-1",
        b"%PDF-1,5",
        b"%PDF-.5",
        b"%pdf-1.5",
        b"%PDF-",
    ],
)
def test_pdf_header_versions_outside_one_point_zero_through_two_point_zero_are_malformed(
    header: bytes,
) -> None:
    """Everything outside the accepted band — an older version, a newer one, or a
    malformed version token — stays `PDF_MALFORMED`."""
    raw = fixtures.pdf_document(b"1 0 obj<</Type/Catalog>>endobj", header=header)
    assert _rejects(raw, "application/pdf").code == "PDF_MALFORMED", header


def test_a_pdf_two_point_zero_declared_as_text_is_still_a_type_mismatch() -> None:
    """Accepting the 2.0 header in the validator must not soften the sniff: the
    magic table keys on `%PDF-`, so text declaring a PDF of any version is caught
    by `TYPE_MISMATCH` before the PDF validator ever runs."""
    raw = fixtures.pdf_document(b"1 0 obj<</Type/Catalog>>endobj", header=b"%PDF-2.0")
    assert _rejects(raw, "text/plain", "notes.txt").code == "TYPE_MISMATCH"


# --------------------------------------------------------------------------- #
# Test row 5d (module half) — text is byte-exact.
# --------------------------------------------------------------------------- #


def test_text_is_stored_byte_exact() -> None:
    """Row 5d: a CRLF, a lone CR, a UTF-8 BOM, a NEL and no trailing newline all
    survive, and the digest is over the bytes as uploaded (§4.1)."""
    raw = "﻿line one\r\nline two\rline threeline four".encode()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw and not raw.endswith(b"\n")
    for declared in ("text/plain", "text/markdown"):
        stored = validate_upload(raw, declared, "notes.txt")
        assert stored.data == raw, "not one byte may be normalized"
        assert stored.size_bytes == len(raw)
        assert stored.sha256 == hashlib.sha256(raw).hexdigest()
        assert stored.content_type == declared, "the declared text type is preserved"


def test_a_markdown_upload_keeps_its_own_stored_type_and_extension() -> None:
    stored = validate_upload(b"# synthetic\n", "text/markdown", "readme")
    assert (stored.content_type, stored.filename) == ("text/markdown", "readme.md")


def test_pdf_bytes_are_stored_exactly_as_uploaded() -> None:
    """D1: validated, not sanitized — the scan rewrites not one byte."""
    raw = fixtures.pdf_document(b"1 0 obj\n<</Type/Catalog>>\nendobj")
    stored = validate_upload(raw, "application/pdf", "sow.pdf")
    assert stored.data == raw
    assert stored.sha256 == hashlib.sha256(raw).hexdigest()


# --------------------------------------------------------------------------- #
# Caps and boundaries.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "declared", ["text/plain", "text/markdown", "application/pdf", "image/png"]
)
def test_the_cap_boundary_is_the_cap_plus_one(declared: str) -> None:
    """At cap + 1 the cap decides and `details.max_bytes` is that one cap; at
    exactly the cap the bytes are judged on their content instead.

    The filler is plain ASCII, so a text part at exactly 1 MiB is *accepted*
    while a PNG or PDF part of the same bytes is refused for what it is — which
    is the point: the size check has stopped having an opinion.
    """
    cap = storage.MAX_INPUT_BYTES[declared]
    at_cap = b"s" * cap
    over = _rejects(at_cap + b"s", declared)
    assert over.code == "DOCUMENT_TOO_LARGE"
    assert over.details == {"max_bytes": cap}
    if declared in ("text/plain", "text/markdown"):
        assert validate_upload(at_cap, declared, "a.txt").size_bytes == cap
    else:
        assert _rejects(at_cap, declared).code != "DOCUMENT_TOO_LARGE"


def test_the_declared_type_is_settled_before_the_cap() -> None:
    """§5.4's order: an unsupported type answers 415 even when the payload is
    also over every cap, so nothing is measured against a cap that has no owner."""
    rejection = _rejects(b"s" * (PDF_CAP + 1), "application/zip")
    assert rejection.code == "DOCUMENT_TYPE_UNSUPPORTED"
    assert rejection.details == {}


def test_an_empty_upload_is_empty_before_it_is_anything_else() -> None:
    for declared in sorted(storage.DECLARED_MEDIA_TYPES):
        rejection = _rejects(b"", declared)
        assert (rejection.code, rejection.details) == ("EMPTY_FILE", {"min_bytes": 1}), declared


# --------------------------------------------------------------------------- #
# `TYPE_MISMATCH` — the declared type chose the validator.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("label", "builder", "declared"),
    [
        ("png as jpeg", fixtures.png, "image/jpeg"),
        ("png as webp", fixtures.png, "image/webp"),
        ("jpeg as png", fixtures.jpeg, "image/png"),
        ("webp as png", fixtures.webp, "image/png"),
        ("png as pdf", fixtures.png, "application/pdf"),
        ("png as text", fixtures.png, "text/plain"),
        ("pdf as png", fixtures.pdf_magic_declared_as_text, "image/png"),
        ("pdf as markdown", fixtures.pdf_magic_declared_as_text, "text/markdown"),
    ],
)
def test_another_known_family_s_magic_is_a_mismatch(
    label: str, builder: object, declared: str
) -> None:
    """Including image-for-image: the declared type chose the validator and the
    bytes disagree with it. Honouring the magic instead would make the declared
    type decorative, and it is what the idempotency fingerprint is built on."""
    assert _rejects(builder(), declared).code == "TYPE_MISMATCH", label  # type: ignore[operator]


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("image/png", "IMAGE_DECODE_FAILED"),
        ("image/jpeg", "IMAGE_DECODE_FAILED"),
        ("image/webp", "IMAGE_DECODE_FAILED"),
        ("application/pdf", "PDF_MALFORMED"),
    ],
)
def test_bytes_with_no_recognisable_signature_fall_to_the_declared_validator(
    declared: str, expected: str
) -> None:
    """No magic means no disagreement to report, so the declared validator gets
    to say what is wrong with the bytes."""
    assert _rejects(b"\x11\x22\x33" * 64, declared).code == expected


def test_text_with_no_recognisable_signature_is_judged_as_text() -> None:
    stored = validate_upload(b"plain synthetic text", "text/plain", "a.txt")
    assert stored.data == b"plain synthetic text"
    assert _rejects("naïve".encode("latin-1"), "text/plain").code == "TEXT_NOT_UTF8"


# --------------------------------------------------------------------------- #
# `normalize_media_type` and `normalize_filename` — the fingerprint inputs.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("text/plain", "text/plain"),
        ("Text/Plain", "text/plain"),
        ("  TEXT/PLAIN  ", "text/plain"),
        ("text/plain; charset=utf-8", "text/plain"),
        ("text/plain;charset=UTF-8", "text/plain"),
        ("APPLICATION/PDF", "application/pdf"),
        ("application/zip", "application/zip"),
        ("", ""),
        ("nonsense", "nonsense"),
    ],
)
def test_normalize_media_type(declared: str, expected: str) -> None:
    """It returns the normalized string even when unsupported: the route checks
    membership, and the fingerprint needs the value either way (§5.4 step 6)."""
    assert normalize_media_type(declared) == expected


def test_normalize_filename_is_nfc_and_trim_only() -> None:
    """Not the sanitizer: the fingerprint is computed before validation knows
    the stored type, so two different raw names must not collide."""
    assert normalize_filename("  report.txt  ") == "report.txt"
    assert normalize_filename("éclair.txt") == "éclair.txt"
    # Everything the sanitizer would remove is still here.
    assert normalize_filename("../../etc/pa<ss>wd") == "../../etc/pa<ss>wd"
    assert normalize_filename("a  b.txt") == "a  b.txt"


# --------------------------------------------------------------------------- #
# Test row 15 — hostile names, driven through `validate_upload` (§4.4).
# --------------------------------------------------------------------------- #

#: Row 15's nine names, plus §12.1's four. Driven here against the *stored*
#: name; row 15 itself drives the same names against the download and export
#: headers, which is Leonardo's half.
HOSTILE_NAMES: tuple[tuple[str, str], ...] = (
    ("a\rb.txt", "ab.txt"),
    ("a\nb.txt", "ab.txt"),
    ("a\r\nb.txt", "ab.txt"),
    ('a"b.txt', "ab.txt"),
    ("a\\b.txt", "b.txt"),
    ("a/b.txt", "b.txt"),
    ('a"; filename="b', "a; filename=b.txt"),
    ("x%0d%0aSet-Cookie:%20y", "x%0d%0aSet-Cookie%20y.txt"),
    ("../../etc/passwd", "passwd.txt"),
    ("CON.pdf", "_CON.txt"),
    ("com1", "_com1.txt"),
    # Windows resolves a device name from the part before the *first* dot and
    # ignores trailing spaces, so both of these still name `CON` — and the
    # second only becomes `CON.txt` after the stem has been trimmed, which is
    # why the check has to run again on the final name.
    ("CON .txt", "_CON.txt"),
    ("CON.notes.txt", "_CON.notes.txt"),
    ("nul.", "_nul.txt"),
    ("....", "document.txt"),
    ("", "document.txt"),
)


@pytest.mark.parametrize(
    ("raw", "expected"), HOSTILE_NAMES, ids=[raw or "empty" for raw, _ in HOSTILE_NAMES]
)
def test_hostile_upload_names_are_sanitized(raw: str, expected: str) -> None:
    stored = validate_upload(b"synthetic text\n", "text/plain", raw)
    assert stored.filename == expected


def test_no_stored_name_can_carry_a_header_injection_byte() -> None:
    """§5.7 treats any byte below 0x20 reaching the header builder as a 500,
    which is only safe because §4.4 cannot produce one."""
    for raw, _expected in HOSTILE_NAMES:
        stored = validate_upload(b"synthetic\n", "text/plain", raw)
        encoded = stored.filename.encode("utf-8")
        assert not any(byte < 0x20 or byte == 0x7F for byte in encoded)
        for forbidden in ('"', "\\", "/", "<", ">", ":", "|", "?", "*"):
            assert forbidden not in stored.filename, (raw, forbidden)


def test_a_stored_name_is_always_valid_utf8_even_with_lone_surrogates() -> None:
    """A multipart header decoded with `surrogateescape` can carry a lone
    surrogate, which would raise on `.encode("utf-8")` and make the stored name
    not storable at all. Dropped with the other `C` categories in step 2."""
    stored = validate_upload(b"synthetic\n", "text/plain", "re\udcffport")
    assert stored.filename == "report.txt"
    assert stored.filename.encode("utf-8").decode("utf-8") == stored.filename


def test_a_long_name_is_capped_at_255_utf8_bytes_without_splitting_a_codepoint() -> None:
    raw = "世界" * 150 + ".bin"  # 900 bytes of CJK
    assert len(raw.encode("utf-8")) > 255
    stored = validate_upload(fixtures.png(), "image/png", raw)
    encoded = stored.filename.encode("utf-8")
    assert len(encoded) <= 255
    assert encoded.decode("utf-8") == stored.filename, "no codepoint was split"
    assert stored.filename.endswith(".png")


def test_the_extension_is_always_the_stored_type_s() -> None:
    """§4.4 step 5's frozen mapping: appended when absent, replaced when
    different, lower-cased when it already matches."""
    cases = (
        ("report", "text/plain", "report.txt"),
        ("report.md", "text/plain", "report.txt"),
        ("report.TXT", "text/plain", "report.txt"),
        ("notes.exe", "application/pdf", "notes.pdf"),
        ("photo.JPG", "image/png", "photo.png"),
        ("archive.tar.gz", "application/pdf", "archive.tar.pdf"),
    )
    for raw, stored_type, expected in cases:
        body, declared = {
            "text/plain": (b"synthetic\n", "text/plain"),
            "application/pdf": (fixtures.pdf_document(b"1 0 obj<</T/C>>endobj"), "application/pdf"),
            "image/png": (fixtures.png(), "image/png"),
        }[stored_type]
        assert validate_upload(body, declared, raw).filename == expected, raw


# --------------------------------------------------------------------------- #
# `archive_member_name` (§8).
# --------------------------------------------------------------------------- #


def test_archive_member_name_prefixes_the_revision_and_keeps_the_extension() -> None:
    taken: set[str] = set()
    assert archive_member_name("sow-v3.pdf", 3, taken=taken) == "3-sow-v3.pdf"
    assert taken == {"3-sow-v3.pdf"}
    # Steps 1-4 only: the extension is kept as given, never replaced.
    assert archive_member_name("notes.md", 1, taken=set()) == "1-notes.md"
    assert archive_member_name("../../etc/passwd", 2, taken=set()) == "2-passwd"
    assert archive_member_name("CON.pdf", 4, taken=set()) == "4-_CON.pdf"
    # The same device-name semantics as the stored name: the part before the
    # first dot, trailing spaces ignored. The `<revision_no>-` prefix means a
    # member name can never resolve to a device anyway, which is exactly why
    # the `_` has to come from step 4 rather than from the prefix.
    assert archive_member_name("CON .pdf", 5, taken=set()) == "5-_CON.pdf"
    assert archive_member_name("CON.notes.pdf", 6, taken=set()) == "6-_CON.notes.pdf"


def test_archive_member_name_resolves_collisions_before_the_extension() -> None:
    taken: set[str] = set()
    names = [archive_member_name("report.pdf", 3, taken=taken) for _ in range(3)]
    assert names == ["3-report.pdf", "3-report (2).pdf", "3-report (3).pdf"]
    assert taken == set(names)


def test_archive_member_names_are_capped_at_255_bytes_after_prefix_and_suffix() -> None:
    long_name = "世" * 400 + ".pdf"
    taken: set[str] = set()
    first = archive_member_name(long_name, 12, taken=taken)
    second = archive_member_name(long_name, 12, taken=taken)
    for name in (first, second):
        assert len(name.encode("utf-8")) <= 255
        assert name.startswith("12-") and name.endswith(".pdf")
        assert name.encode("utf-8").decode("utf-8") == name
    assert first != second and second.endswith(" (2).pdf")


def test_a_name_that_sanitizes_to_nothing_still_gets_a_member_name() -> None:
    assert archive_member_name("   ...   ", 7, taken=set()) == "7-document"


# --------------------------------------------------------------------------- #
# Member names cannot be made to read as a path or a direction (§8, W6-M4).
# --------------------------------------------------------------------------- #
#
# A member name is the one output of §4.4 that an extractor treats as a *path*,
# and `export.py` builds it from `original_filename` — the raw uploaded name,
# which §4.4 step 1 has never seen. Two classes of character survive steps 1-4
# and mean something to a reader that they do not mean to `str.split("/")`: the
# bidi controls, which can reverse how a name is displayed so that
# `evil\u202etxt.exe` reads as `evil.exe` written backwards, and the slash
# lookalikes, which look like a separator in a listing without being one.

#: Every bidi control W6-M4 names, each one a `Cf` character that step 2's `Cc`
#: and `Cs` categories deliberately do not cover.
BIDI_CONTROLS: tuple[str, ...] = (
    "\u202a",  # LEFT-TO-RIGHT EMBEDDING
    "\u202b",  # RIGHT-TO-LEFT EMBEDDING
    "\u202c",  # POP DIRECTIONAL FORMATTING
    "\u202d",  # LEFT-TO-RIGHT OVERRIDE
    "\u202e",  # RIGHT-TO-LEFT OVERRIDE
    "\u2066",  # LEFT-TO-RIGHT ISOLATE
    "\u2067",  # RIGHT-TO-LEFT ISOLATE
    "\u2068",  # FIRST STRONG ISOLATE
    "\u2069",  # POP DIRECTIONAL ISOLATE
    "\u200e",  # LEFT-TO-RIGHT MARK
    "\u200f",  # RIGHT-TO-LEFT MARK
    "\u061c",  # ARABIC LETTER MARK
)

#: Every separator lookalike, with the real separator it is mapped to.
SEPARATOR_LOOKALIKES: tuple[str, ...] = (
    "\u1735",  # PHILIPPINE SINGLE PUNCTUATION
    "\u2044",  # FRACTION SLASH
    "\u2215",  # DIVISION SLASH
    "\u27cb",  # MATHEMATICAL RISING DIAGONAL
    "\u27cd",  # MATHEMATICAL FALLING DIAGONAL
    "\u29f5",  # REVERSE SOLIDUS OPERATOR
    "\u29f8",  # BIG SOLIDUS
    "\u29f9",  # BIG REVERSE SOLIDUS
    "\ufe68",  # SMALL REVERSE SOLIDUS
    "\uff0f",  # FULLWIDTH SOLIDUS
    "\uff3c",  # FULLWIDTH REVERSE SOLIDUS
    "\U0001f67c",  # VERY HEAVY SOLIDUS
    "\U0001f67d",  # VERY HEAVY REVERSE SOLIDUS
)


def test_the_member_name_character_classes_are_exactly_the_ones_documented() -> None:
    """Asserted as data, both ways: a character added to the module's table has
    to be added to the lists above, and nothing else is quietly stripped."""
    assert {ord(character) for character in BIDI_CONTROLS} | {
        ord(character) for character in SEPARATOR_LOOKALIKES
    } == set(storage._SPOOFED_SEPARATORS)
    for character in BIDI_CONTROLS:
        assert storage._SPOOFED_SEPARATORS[ord(character)] is None, character
    for character in SEPARATOR_LOOKALIKES:
        assert storage._SPOOFED_SEPARATORS[ord(character)] in ("/", "\\"), character


@pytest.mark.parametrize("control", BIDI_CONTROLS, ids=[hex(ord(c)) for c in BIDI_CONTROLS])
def test_a_bidi_control_never_reaches_a_member_name(control: str) -> None:
    """Removed rather than replaced: a bidi control is not a separator and not a
    character anyone meant to name a file with."""
    assert archive_member_name(f"a{control}b.txt", 1, taken=set()) == "1-ab.txt"
    assert archive_member_name(f"{control}report.pdf", 2, taken=set()) == "2-report.pdf"
    assert archive_member_name(f"evil{control}txt.exe", 3, taken=set()) == "3-eviltxt.exe"


@pytest.mark.parametrize(
    "lookalike", SEPARATOR_LOOKALIKES, ids=[hex(ord(c)) for c in SEPARATOR_LOOKALIKES]
)
def test_a_separator_lookalike_is_read_as_the_separator_it_imitates(lookalike: str) -> None:
    """Mapped to the real separator *before* step 1 splits, so it is handled
    exactly as `/` already is: the final segment wins and nothing that looks like
    a path survives into the member name."""
    assert archive_member_name(f"a{lookalike}..{lookalike}b.txt", 1, taken=set()) == "1-b.txt"
    assert archive_member_name(f"dir{lookalike}report.pdf", 2, taken=set()) == "2-report.pdf"
    assert lookalike not in archive_member_name(f"a{lookalike}b.txt", 3, taken=set())


def test_a_member_name_of_nothing_but_lookalikes_still_gets_one() -> None:
    """Every segment is empty once the lookalikes are separators, so step 7's
    fallback is what is left — not a name made of leftover punctuation."""
    assert archive_member_name("\uff0f\u2215\u202e", 7, taken=set()) == "7-document"


def test_the_cap_and_the_collision_suffix_hold_on_a_spoofed_name() -> None:
    """The two invariants most likely to be broken by a pre-pass: a name whose
    bytes are mostly strippable must still come out inside 255 bytes, and two of
    them must still differ."""
    long_name = "世\u202e" * 400 + "\u200f" * 50 + ".pdf"
    taken: set[str] = set()
    first = archive_member_name(long_name, 12, taken=taken)
    second = archive_member_name(long_name, 12, taken=taken)
    for name in (first, second):
        assert len(name.encode("utf-8")) <= 255
        assert name.startswith("12-") and name.endswith(".pdf")
        assert name.encode("utf-8").decode("utf-8") == name, "no codepoint was split"
        assert not any(character in name for character in BIDI_CONTROLS + SEPARATOR_LOOKALIKES)
    assert first != second and second.endswith(" (2).pdf")
    # The 255 bytes are spent on the name, not on characters that were going to
    # be removed: every `世` here is paired with a three-byte control, so a strip
    # that ran after the truncation would leave only about half as many.
    assert first.count("世") >= 80
    assert taken == {first, second}


def test_no_member_name_can_carry_a_spoofing_character_at_all() -> None:
    """The closure check over every name this file drives, the device and
    collision paths included."""
    taken: set[str] = set()
    spoofed = "".join(BIDI_CONTROLS) + "".join(SEPARATOR_LOOKALIKES)
    for raw in (f"CON{spoofed}.pdf", f"{spoofed}CON.pdf", f"a{spoofed}b.txt", spoofed, spoofed):
        member = archive_member_name(raw, 9, taken=taken)
        assert not any(character in member for character in spoofed), raw


def test_the_stored_upload_name_is_deliberately_left_alone() -> None:
    """W6-M4 option (b): the pre-pass is `archive_member_name`'s own, so an
    upload's stored name keeps the bytes §4.4 steps 1-7 have always kept.

    The stored name is a published contract value — the API returns it, the
    manifest repeats it and §5.7 is written against exactly the characters §4.4
    can produce — and it is never used as a path, while a member name is a path
    by definition. Widening step 2 instead would change that contract for every
    name carrying a `Cf` character, which is a §4.4 decision rather than a §8 fix.
    """
    stored = validate_upload(b"synthetic text\n", "text/plain", "a\u202eb\uff0fc")
    assert stored.filename == "a\u202eb\uff0fc.txt"
    # And the member name built from that same raw upload name is not.
    assert archive_member_name("a\u202eb\uff0fc", 1, taken=set()) == "1-c"


# --------------------------------------------------------------------------- #
# Export serialization (§8).
# --------------------------------------------------------------------------- #


def _entry(document_id: int, revision_no: int, content_type: str, data: bytes) -> ExportEntry:
    name = archive_member_name(f"member-{revision_no}.bin", revision_no, taken=set())
    return ExportEntry(
        document_id=document_id,
        revision_no=revision_no,
        member_path=f"revisions/{document_id}/{name}",
        content_type=content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
    )


MANIFEST = {
    "schema_version": 1,
    "exported_at": "2026-12-29T00:00:00+00:00",
    "exporter_user_id": 3,
    "project": {"id": 1, "slug": "synthetic-project"},
    "documents": [{"id": 7, "title": "naïve — ünicode"}],
}


def test_export_entry_has_exactly_the_seven_section_4_4_fields() -> None:
    assert [field.name for field in fields(ExportEntry)] == [
        "document_id",
        "revision_no",
        "member_path",
        "content_type",
        "size_bytes",
        "sha256",
        "data",
    ]


def test_export_round_trips_and_every_sha256sums_line_verifies() -> None:
    """§8's own verification procedure, as a test: `sha256sum -c SHA256SUMS`
    over every member, the manifest's digest against `X-Sigma-Manifest-SHA256`,
    and nothing in the archive the sums file does not list."""
    entries = [
        _entry(7, 1, "text/plain", b"line one\r\nline two\n"),
        _entry(7, 2, "application/pdf", fixtures.pdf_document(b"1 0 obj<</T/C>>endobj")),
        _entry(7, 3, "image/png", fixtures.png()),
    ]
    with tempfile.SpooledTemporaryFile(max_size=1 << 20) as spool:
        bytes_written, manifest_sha256 = build_export_zip(entries, MANIFEST, spool=spool)
        spool.seek(0)
        blob = spool.read()
    assert bytes_written == len(blob), "bytes_written is the archive length"

    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert archive.namelist() == [
            "manifest.json",
            "SHA256SUMS",
            *[entry.member_path for entry in entries],
        ]
        manifest_bytes = archive.read("manifest.json")
        assert hashlib.sha256(manifest_bytes).hexdigest() == manifest_sha256
        assert json.loads(manifest_bytes) == MANIFEST
        assert list(json.loads(manifest_bytes)) == list(MANIFEST), "key order is preserved"
        assert "naïve".encode() in manifest_bytes, "ensure_ascii=False"

        lines = archive.read("SHA256SUMS").decode("utf-8").splitlines(keepends=True)
        listed = {}
        for line in lines:
            assert line.endswith("\n")
            digest, _, path = line[:-1].partition("  ")
            listed[path] = digest
        # The line set is exactly {content members} + {manifest.json}, with no
        # line for SHA256SUMS, which cannot vouch for itself.
        assert set(listed) == {"manifest.json", *[entry.member_path for entry in entries]}
        for path, digest in listed.items():
            assert hashlib.sha256(archive.read(path)).hexdigest() == digest, path
        for entry in entries:
            assert archive.read(entry.member_path) == entry.data
            assert listed[entry.member_path] == entry.sha256


def test_export_output_is_deterministic() -> None:
    """Fixed timestamps and a fixed deflate level, so two exports of one
    snapshot are byte-identical and the archive's digest does not depend on when
    it was built."""
    entries = [_entry(7, 1, "text/plain", b"synthetic text\n" * 40)]
    blobs = []
    for _ in range(2):
        with tempfile.SpooledTemporaryFile(max_size=1 << 20) as spool:
            build_export_zip(entries, MANIFEST, spool=spool)
            spool.seek(0)
            blobs.append(spool.read())
    assert blobs[0] == blobs[1]
    with zipfile.ZipFile(io.BytesIO(blobs[0])) as archive:
        assert {info.date_time for info in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}


def test_already_compressed_media_is_stored_and_text_is_deflated_when_smaller() -> None:
    """§8: no member is ever larger than its `size_bytes` plus the ZIP per-member
    overhead, which is what makes the preflight a true upper bound."""
    compressible = b"synthetic text\n" * 500
    # Deterministic noise: DEFLATE *expands* it, which is the case that makes
    # §8's "assume zero compression gain" preflight a true upper bound.
    incompressible = random.Random(fixtures.NOISE_SEED).randbytes(4096)
    assert len(zlib.compress(incompressible, 9)) > len(incompressible)
    entries = [
        _entry(7, 1, "text/plain", compressible),
        _entry(7, 2, "text/plain", incompressible),
        _entry(7, 3, "image/png", fixtures.png()),
        _entry(7, 4, "application/pdf", fixtures.pdf_document(b"1 0 obj<</T/C>>endobj")),
    ]
    with tempfile.SpooledTemporaryFile(max_size=1 << 20) as spool:
        build_export_zip(entries, MANIFEST, spool=spool)
        spool.seek(0)
        blob = spool.read()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        methods = {info.filename: info.compress_type for info in archive.infolist()}
        for info in archive.infolist():
            assert info.compress_size <= info.file_size, info.filename
    assert methods[entries[0].member_path] == zipfile.ZIP_DEFLATED
    assert methods[entries[1].member_path] == zipfile.ZIP_STORED
    assert methods[entries[2].member_path] == zipfile.ZIP_STORED
    assert methods[entries[3].member_path] == zipfile.ZIP_STORED


class _LazyEntry:
    """An entry whose bytes are produced on demand, counting every read."""

    def __init__(self, entry: ExportEntry) -> None:
        self._entry = entry
        self.reads = 0
        for name in ("document_id", "revision_no", "member_path", "content_type",
                     "size_bytes", "sha256"):
            setattr(self, name, getattr(entry, name))

    @property
    def data(self) -> bytes:
        self.reads += 1
        return self._entry.data


def test_each_entry_s_data_is_read_exactly_once() -> None:
    """§4.4: entries are accessed one at a time and `.data` is read once per
    entry, so a caller may hand over a lazy sequence rather than a 500 MiB list.
    `SHA256SUMS` needs the digests, not the bytes, which is why it can be
    written before any content member."""
    lazy = [_LazyEntry(_entry(7, index, "text/plain", b"body %d\n" % index)) for index in (1, 2, 3)]
    with tempfile.SpooledTemporaryFile(max_size=1 << 20) as spool:
        build_export_zip(lazy, MANIFEST, spool=spool)  # type: ignore[arg-type]
    assert [entry.reads for entry in lazy] == [1, 1, 1]


def test_serialize_manifest_is_the_same_bytes_the_preflight_measures() -> None:
    """§8's preflight measures `len()` of the encoded manifest, never a character
    count — a 2000-byte Unicode note can expand to several JSON bytes per source
    byte — so the serializer is exposed rather than reimplemented."""
    manifest = {"note": "é" * 2000, "nested": {"b": 1, "a": 2}}
    encoded = serialize_manifest(manifest)
    assert isinstance(encoded, bytes)
    assert encoded.decode("utf-8") == json.dumps(manifest, ensure_ascii=False)
    assert list(json.loads(encoded)["nested"]) == ["b", "a"], "key order is not sorted"
    assert len(encoded) != len(json.dumps(manifest, ensure_ascii=False))

    with tempfile.SpooledTemporaryFile(max_size=1 << 20) as spool:
        _written, digest = build_export_zip([], manifest, spool=spool)
        spool.seek(0)
        with zipfile.ZipFile(io.BytesIO(spool.read())) as archive:
            assert archive.read("manifest.json") == encoded
    assert digest == hashlib.sha256(encoded).hexdigest()


def test_checksums_lines_are_sha256sum_compatible() -> None:
    assert storage.checksums_line("a" * 64, "revisions/7/3-sow.pdf") == (
        "a" * 64 + "  revisions/7/3-sow.pdf\n"
    )


def test_build_export_zip_leaves_the_spool_open_for_the_ceiling_check() -> None:
    """§8 checks the spool length before any header is sent, so the serializer
    must not close what it was handed."""
    with tempfile.SpooledTemporaryFile(max_size=1 << 20) as spool:
        bytes_written, _digest = build_export_zip([], MANIFEST, spool=spool)
        assert not spool.closed, "the serializer closed the caller's spool"
        spool.seek(0)
        assert len(spool.read()) == bytes_written


# --------------------------------------------------------------------------- #
# `read_revision_content` — the contract of its failure mode (§3.3).
# --------------------------------------------------------------------------- #


def test_a_missing_contents_row_raises_its_own_non_rejection_exception() -> None:
    """§3.3: a revision whose contents row is missing is a **500**, not a 404 —
    a 404 would hide a corrupted aggregate, and a `DocumentRejected` would blame
    the caller for a row they never touched. So the type is deliberately neither
    an HTTP exception nor a `DocumentRejected`."""
    assert issubclass(DocumentContentMissing, RuntimeError)
    assert not issubclass(DocumentContentMissing, DocumentRejected)
    # Not an HTTP exception either: nothing in this module imports starlette or
    # fastapi, which is what keeps the seam callable outside a request at all.
    assert "HTTPException" not in str(DocumentContentMissing.__mro__)
    error = DocumentContentMissing("revision 7 has no contents row")
    assert not isinstance(error, DocumentRejected)
    assert "7" in str(error)
