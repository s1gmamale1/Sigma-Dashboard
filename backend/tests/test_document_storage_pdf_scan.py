"""The PDF gate's fail-closed rule, driven on the evasions of §4.2.

`test_document_storage.py` holds row 5 and the shape of the module; this file
holds one property only, the one §4.2 step 5 exists for: **a stream this gate
cannot see into is refused, never skipped**. Every case here is a way a
dictionary can be made to read as something other than what it is — a nested or
duplicate key, a `>>` inside a string or a comment, a dictionary further away
than the window, a token budget — plus the three arithmetic boundaries the rule
rests on (the inflate ratio's denominator, the 50 MiB total, and the chunk
boundary the name scan carries across).

Every synthetic PDF here is assembled from `_w6_document_fixtures` so the
assertions can depend on its exact bytes. The one exception is the real-PDF
control at the end of this file, which is the whole reason it exists: a gate
that refuses everything it cannot see into is only useful if the files real
producers write still go through, and that cannot be proved by bytes the test
wrote itself. Those eight files are committed under
`backend/tests/fixtures/w6_real_pdfs/`.
"""

from __future__ import annotations

import re
import zlib
from pathlib import Path

import pytest

from backend.app import document_storage as storage
from backend.app.document_storage import DocumentRejected, validate_upload
from backend.tests import _w6_document_fixtures as fixtures

PDF_CAP = storage.MAX_INPUT_BYTES["application/pdf"]


def _rejects(raw: bytes, label: str = "") -> DocumentRejected:
    with pytest.raises(DocumentRejected) as caught:
        validate_upload(raw, "application/pdf", "synthetic.pdf")
    return caught.value


def _accepts(raw: bytes, label: str = "") -> None:
    stored = validate_upload(raw, "application/pdf", "synthetic.pdf")
    assert stored.content_type == "application/pdf", label
    assert stored.size_bytes == len(raw), label


def _flate(payload: bytes) -> bytes:
    return zlib.compress(payload, 9)


# --------------------------------------------------------------------------- #
# A genuine stream whose dictionary cannot be classified is refused (§4.2.5).
# --------------------------------------------------------------------------- #

#: Each case is a *whole* indirect object: a dictionary written so that a reader
#: which does not tokenize properly sees a different `/Type` or `/Filter` than
#: the one that is really there. Every one of them really is an `/ObjStm` this
#: gate cannot inflate, so the only correct answer is `PDF_UNINSPECTABLE` —
#: under a naive scan each is instead skipped without inspection, which is the
#: fail-open this file exists to close.
_UNCLASSIFIABLE: tuple[tuple[str, bytes], ...] = (
    (
        "nested /Type read as the dictionary's own",
        (
            b"1 0 obj\n<</DecodeParms<</Type/Page>>/Type/ObjStm/Filter/LZWDecode/N 1>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
    (
        "duplicate /Type, the first one benign",
        (
            b"1 0 obj\n<</Type/Page/Type/ObjStm/Filter/LZWDecode/N 1>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
    (
        "nested /Filter read as the dictionary's own",
        (
            b"1 0 obj\n<</DecodeParms<</Filter/FlateDecode>>/Type/ObjStm/Filter/LZWDecode>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
    (
        "a row of >> hidden inside a literal string",
        (
            b"1 0 obj\n<</T(>> stream)/Type/ObjStm/Filter/LZWDecode>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
    (
        "a row of << >> hidden inside a comment",
        (
            b"1 0 obj\n<</Type/ObjStm/Filter/LZWDecode% << >> >>\n>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
    (
        "a hex string carrying the delimiters",
        (
            b"1 0 obj\n<</T<3e3e>/Type/ObjStm/Filter/LZWDecode>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
    (
        "no dictionary opens at all",
        b"1 0 obj\n/Type/ObjStm>>\nstream\nsynthetic-opaque\nendstream\nendobj",
    ),
)

#: Dictionaries this gate *can* read and still will not vouch for: a filter it
#: would have to chain, an element it would have to resolve, a predictor it
#: would have to undo, a body that is not in the file. Each one used to be
#: counted as inspected — no inflate ran, and the name sat inside an accounted
#: range — which is the same fail-open from the other direction.
_UNSUPPORTED: tuple[tuple[str, bytes], ...] = (
    (
        "a filter chain beginning with Flate",
        b"1 0 obj\n<</Filter[/FlateDecode/DCTDecode]>>\nstream\n"
        + _flate(b"synthetic")
        + b"\nendstream\nendobj",
    ),
    (
        "a filter array holding Flate beside an indirect element",
        b"1 0 obj\n<</Filter[/FlateDecode 2 0 R]>>\nstream\n"
        + _flate(b"synthetic")
        + b"\nendstream\nendobj",
    ),
    (
        "a filter array nested one deeper",
        b"1 0 obj\n<</Filter[[/FlateDecode]]>>\nstream\n"
        + _flate(b"synthetic")
        + b"\nendstream\nendobj",
    ),
    (
        "an indirect /Filter",
        b"1 0 obj\n<</Filter 2 0 R>>\nstream\n" + _flate(b"synthetic") + b"\nendstream\nendobj",
    ),
    (
        "a predictor on an ordinary stream",
        b"1 0 obj\n<</Filter/FlateDecode/DecodeParms<</Predictor 12/Columns 5>>>>\nstream\n"
        + _flate(b"\x02\x00\x00\x00\x00" * 4)
        + b"\nendstream\nendobj",
    ),
    (
        "a predictor on an object stream",
        b"1 0 obj\n<</Type/ObjStm/N 1/First 6/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 12/Columns 5>>>>\nstream\n"
        + _flate(b"2 0 <</T/P>>")
        + b"\nendstream\nendobj",
    ),
    (
        "an unknown predictor value on an xref stream",
        b"1 0 obj\n<</Type/XRef/W[1 2 1]/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 3/Columns 5>>>>\nstream\n"
        + _flate(b"\x02\x00\x00\x00\x00" * 4)
        + b"\nendstream\nendobj",
    ),
    (
        "an unreadable predictor parameter on an xref stream",
        b"1 0 obj\n<</Type/XRef/W[1 2 1]/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 12/Columns 2 0 R>>>>\nstream\n"
        + _flate(b"\x02\x00\x00\x00\x00" * 4)
        + b"\nendstream\nendobj",
    ),
    (
        "an indirect /DecodeParms on an xref stream",
        b"1 0 obj\n<</Type/XRef/W[1 2 1]/Filter/FlateDecode/DecodeParms 2 0 R>>\nstream\n"
        + _flate(b"\x02\x00\x00\x00\x00" * 4)
        + b"\nendstream\nendobj",
    ),
    (
        "a Flate stream whose body is an external file",
        b"1 0 obj\n<</Filter/FlateDecode/F(synthetic.bin)>>\nstream\n"
        + _flate(b"synthetic")
        + b"\nendstream\nendobj",
    ),
)


@pytest.mark.parametrize(("label", "body"), _UNSUPPORTED, ids=[c[0] for c in _UNSUPPORTED])
def test_a_stream_this_gate_cannot_fully_decode_is_refused(label: str, body: bytes) -> None:
    assert _rejects(fixtures.pdf_document(body), label).code == "PDF_UNINSPECTABLE", label


@pytest.mark.parametrize(("label", "body"), _UNCLASSIFIABLE, ids=[c[0] for c in _UNCLASSIFIABLE])
def test_a_genuine_stream_whose_dictionary_cannot_be_read_is_refused(
    label: str, body: bytes
) -> None:
    assert _rejects(fixtures.pdf_document(body), label).code == "PDF_UNINSPECTABLE", label


def test_a_dictionary_further_away_than_the_window_is_refused() -> None:
    """The window is a cost bound, not a licence to guess: a `stream` whose
    dictionary runs past it is uninspectable, not unfiltered."""
    padding = b"(" + b"p" * (storage._PDF_MAX_DICT_BYTES + 2048) + b")"
    body = (
        b"1 0 obj\n<</Pad" + padding + b"/Type/ObjStm/Filter/LZWDecode>>\n"
        b"stream\nsynthetic-opaque\nendstream\nendobj"
    )
    assert _rejects(fixtures.pdf_document(body)).code == "PDF_UNINSPECTABLE"


def test_a_dictionary_over_the_token_budget_is_refused() -> None:
    """The per-object token budget is the other cost bound, and it fails the
    same way: a dictionary this gate stopped reading is one it cannot classify."""
    filler = b"/K 1 " * (storage._PDF_MAX_DICT_ITEMS + 16)
    body = (
        b"1 0 obj\n<<" + filler + b"/Type/ObjStm/Filter/LZWDecode>>\n"
        b"stream\nsynthetic-opaque\nendstream\nendobj"
    )
    assert len(body) < storage._PDF_MAX_DICT_BYTES, "the budget trips before the window"
    assert _rejects(fixtures.pdf_document(body)).code == "PDF_UNINSPECTABLE"


def test_a_fake_keyword_cannot_make_a_later_genuine_stream_go_uninspected() -> None:
    """The word `stream` inside a literal string is not a stream start — nothing
    closes a dictionary in front of it — so it is skipped. It must be skipped as
    *one word*: skipping a body instead would jump the scan over the real
    `/ObjStm` that follows and leave it uninspected."""
    raw = fixtures.pdf_document(
        b"1 0 obj\n<</Note(a stream of consciousness)>>\nendobj\n"
        + fixtures.pdf_stream_object(2, b"/Type/ObjStm/N 1/Filter/LZWDecode", b"opaque")
    )
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


def test_an_objstm_named_through_an_indirect_type_is_refused() -> None:
    """`/Type 2 0 R` resolves to `/ObjStm` only by following the object graph
    §4.2 refuses to build. The name is in the file and no inspected dictionary
    accounts for it, which is cheap to see and enough to be conservative about."""
    raw = fixtures.pdf_document(
        fixtures.pdf_stream_object(1, b"/Type 2 0 R/N 1/Filter/LZWDecode", b"opaque")
        + b"\n2 0 obj\n/ObjStm\nendobj"
    )
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


def test_a_filter_named_through_an_indirect_reference_is_refused() -> None:
    """The same accounting, from the other side: `/Filter 2 0 R` with
    `/FlateDecode` sitting in object 2 is a Flate stream this gate did not
    inflate, and nothing it did inspect accounts for that name."""
    raw = fixtures.pdf_document(
        fixtures.pdf_stream_object(1, b"/Type/XObject/Length 6/Filter 2 0 R", b"opaque")
        + b"\n2 0 obj\n/FlateDecode\nendobj"
    )
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


def test_a_stream_with_no_endstream_is_refused() -> None:
    """A body that cannot be located is a body that cannot be inspected."""
    raw = fixtures.pdf_document(b"1 0 obj\n<</Length 4>>\nstream\nopaque\nendobj")
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


# --------------------------------------------------------------------------- #
# Benign PDFs the stricter rule must still accept.
# --------------------------------------------------------------------------- #

_BENIGN: tuple[tuple[str, bytes], ...] = (
    (
        "indirect /Length",
        b"1 0 obj\n<</Filter/FlateDecode/Length 2 0 R>>\nstream\n"
        + _flate(b"synthetic page content")
        + b"\nendstream\nendobj\n2 0 obj\n31\nendobj",
    ),
    (
        "a comment between >> and stream",
        b"1 0 obj\n<</Filter/FlateDecode/Length 31>>% the dictionary ends above\n"
        b"stream\n" + _flate(b"synthetic page content") + b"\nendstream\nendobj",
    ),
    (
        "whitespace after the keyword before the EOL",
        b"1 0 obj\n<</Filter/FlateDecode/Length 31>>\nstream  \n"
        + _flate(b"synthetic page content")
        + b"\nendstream\nendobj",
    ),
    (
        "an xref stream with /DecodeParms",
        b"1 0 obj\n<</Type/XRef/W[1 2 1]/Size 4/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 12/Columns 5>>>>\nstream\n"
        + _flate(b"\x02\x00\x00\x00\x00" * 4)
        + b"\nendstream\nendobj",
    ),
    (
        "an image stream with a filter array beside a parameter array",
        b"1 0 obj\n<</Type/XObject/Subtype/Image/Width 2/Height 2"
        b"/Filter[/FlateDecode]/DecodeParms[<</Predictor 12/Columns 5>>]>>\nstream\n"
        + _flate(b"\x02\x00\x00\x00\x00" * 4)
        + b"\nendstream\nendobj",
    ),
    (
        "a null /DecodeParms",
        b"1 0 obj\n<</Filter/FlateDecode/DecodeParms null>>\nstream\n"
        + _flate(b"synthetic page content")
        + b"\nendstream\nendobj",
    ),
    (
        "an object stream whose parameters carry no predictor",
        b"1 0 obj\n<</Type/ObjStm/N 1/First 6/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 1>>>>\nstream\n"
        + _flate(b"2 0 <</T/P>>")
        + b"\nendstream\nendobj",
    ),
    (
        "an uncompressed stream",
        b"1 0 obj\n<</Length 22>>\nstream\nsynthetic page content\nendstream\nendobj",
    ),
    (
        "a stream whose dictionary carries a literal string",
        (
            b"1 0 obj\n<</Author(A. Synthetic \\(ed\\))/Length 22>>\n"
            b"stream\nsynthetic page content\nendstream\nendobj"
        ),
    ),
)


@pytest.mark.parametrize(("label", "body"), _BENIGN, ids=[c[0] for c in _BENIGN])
def test_benign_streams_are_still_accepted(label: str, body: bytes) -> None:
    _accepts(fixtures.pdf_document(body), label)


def test_a_dctdecode_image_stream_is_accepted() -> None:
    """An image stream is not inflatable and does not have to be: only an
    `/ObjStm` must be, and a `/DCTDecode` dictionary says plainly what it is."""
    body = (
        b"1 0 obj\n<</Type/XObject/Subtype/Image/Width 120/Height 80"
        b"/ColorSpace/DeviceRGB/BitsPerComponent 8/Filter/DCTDecode>>\nstream\n"
        + fixtures.jpeg()
        + b"\nendstream\nendobj"
    )
    _accepts(fixtures.pdf_document(body))


def test_several_streams_in_one_file_are_each_classified() -> None:
    """The scan resumes after each body, so a skipped stream does not shadow the
    next dictionary and an inflated one does not shadow the next body."""
    raw = fixtures.pdf_document(
        b"\n".join(
            (
                b"1 0 obj\n<</Length 22>>\nstream\nsynthetic page content\nendstream\nendobj",
                fixtures.pdf_stream_object(
                    2, b"/Type/ObjStm/N 1/First 6/Filter/FlateDecode", _flate(b"2 0 <</T/P>>")
                ),
                b"3 0 obj\n<</Filter/FlateDecode>>\nstream\n"
                + _flate(b"synthetic")
                + b"\nendstream\nendobj",
            )
        )
    )
    _accepts(raw)


def test_active_content_in_the_last_of_several_streams_is_still_found() -> None:
    """The same file, with `/Launch` compressed into the third stream."""
    raw = fixtures.pdf_document(
        b"\n".join(
            (
                b"1 0 obj\n<</Length 22>>\nstream\nsynthetic page content\nendstream\nendobj",
                fixtures.pdf_stream_object(
                    2, b"/Type/ObjStm/N 1/First 6/Filter/FlateDecode", _flate(b"2 0 <</T/P>>")
                ),
                fixtures.pdf_stream_object(
                    3, b"/Filter/FlateDecode", _flate(b"4 0 <</S/Launch>>")
                ),
            )
        )
    )
    rejection = _rejects(raw)
    assert (rejection.code, rejection.details) == ("PDF_ACTIVE_CONTENT", {"found": "Launch"})


# --------------------------------------------------------------------------- #
# A `#` that does not decode is a literal, not a refusal (§4.2.2 as ruled).
# --------------------------------------------------------------------------- #

#: A real XMP packet's namespace URI ends in `#`, and `/22-rdf-syntax-ns#` is a
#: name token as far as the scan is concerned. Every PDF producer that writes
#: metadata writes this, so treating it as a malformed escape refused ordinary
#: files.
_XMP = (
    b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
    b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
    b'<rdf:Description rdf:about="" xmlns:pdf="http://ns.adobe.com/pdf/1.3/"/>\n'
    b'</rdf:RDF>\n<?xpacket end="w"?>'
)

_LITERAL_HASH: tuple[tuple[str, bytes], ...] = (
    (
        "an XMP packet in an uncompressed stream",
        b"1 0 obj\n<</Type/Metadata/Subtype/XML>>\nstream\n" + _XMP + b"\nendstream\nendobj",
    ),
    (
        "binary noise in an uncompressed stream",
        b"1 0 obj\n<</Length 4096>>\nstream\n"
        + fixtures.byte_noise(4096)
        + b"\nendstream\nendobj",
    ),
    (
        "binary noise inside an inflated object stream",
        b"1 0 obj\n<</Type/ObjStm/N 1/First 6/Filter/FlateDecode>>\nstream\n"
        + _flate(b"2 0 <</T/a#zz/K/a#4>>" + fixtures.byte_noise(2048, seed=7))
        + b"\nendstream\nendobj",
    ),
    (
        "a name that is nothing but a hash",
        b"1 0 obj\n<</K/#/J#/S#zz>>\nendobj",
    ),
)


@pytest.mark.parametrize(("label", "body"), _LITERAL_HASH, ids=[c[0] for c in _LITERAL_HASH])
def test_bytes_that_decode_to_no_name_at_all_are_accepted(label: str, body: bytes) -> None:
    """Raw and inflated alike: a `#` without two hex digits leaves the name the
    literal bytes it was, which is simply not a watched class."""
    _accepts(fixtures.pdf_document(body), label)


def test_a_forbidden_name_beside_a_malformed_one_is_still_refused() -> None:
    """The reading is per escape, not per token, in a stream body as well: the
    malformed neighbour buys `/J#61vaScript` no exemption."""
    raw = fixtures.pdf_document(
        b"1 0 obj\n<</Type/ObjStm/N 1/First 6/Filter/FlateDecode>>\nstream\n"
        + _flate(b"2 0 <</K/a#zz/S/J#61vaScript>>" + fixtures.byte_noise(2048, seed=11))
        + b"\nendstream\nendobj"
    )
    rejection = _rejects(raw)
    assert (rejection.code, rejection.details) == ("PDF_ACTIVE_CONTENT", {"found": "JavaScript"})


#: The other side of the ruling: a key whose `#` does not decode is a literal
#: key, so `/Filt#zzer` is **not** this dictionary's filter and `/Typ#zze` is not
#: its type. That used to be refused as a malformed escape; now it has to fail
#: closed on the accounting instead, which is what each of these checks — in
#: every one the watched name the dictionary carries is one no entry it could
#: read accounts for.
_HASH_HIDDEN_KEYS: tuple[tuple[str, bytes], ...] = (
    (
        "a flate filter behind a literal key, on an object stream",
        b"1 0 obj\n<</Type/ObjStm/N 1/Filt#zzer/FlateDecode>>\nstream\n"
        + _flate(b"2 0 <</S/Launch>>")
        + b"\nendstream\nendobj",
    ),
    (
        "a flate filter behind a literal key",
        b"1 0 obj\n<</Filt#zzer/FlateDecode>>\nstream\n"
        + _flate(b"2 0 <</S/Launch>>")
        + b"\nendstream\nendobj",
    ),
    (
        "an /ObjStm type behind a literal key, beside a filter that is read",
        b"1 0 obj\n<</Typ#zze/ObjStm/N 1/Filter/FlateDecode>>\nstream\n"
        + _flate(b"2 0 <</T/P>>")
        + b"\nendstream\nendobj",
    ),
    (
        "a duplicate /Type written as a literal twin",
        (
            b"1 0 obj\n<</Type/Page/Typ#zze/ObjStm/Filter/LZWDecode>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
    ),
)


@pytest.mark.parametrize(
    ("label", "body"), _HASH_HIDDEN_KEYS, ids=[c[0] for c in _HASH_HIDDEN_KEYS]
)
def test_a_watched_name_behind_a_literal_hash_key_still_fails_closed(
    label: str, body: bytes
) -> None:
    assert _rejects(fixtures.pdf_document(body), label).code == "PDF_UNINSPECTABLE", label


def test_a_literal_hash_on_slash_f_means_the_body_is_inflated_after_all() -> None:
    """`/F` is refused because an external body is not in this file to inflate.
    `/F#zz` is not `/F`, so the body *is* this file's: it is inflated, scanned,
    and the `/Launch` hidden in it is found. The literal reading inspects more
    here, not less."""
    raw = fixtures.pdf_document(
        b"1 0 obj\n<</Filter/FlateDecode/F#zz(synthetic.bin)>>\nstream\n"
        + _flate(b"2 0 <</S/Launch>>")
        + b"\nendstream\nendobj"
    )
    rejection = _rejects(raw)
    assert (rejection.code, rejection.details) == ("PDF_ACTIVE_CONTENT", {"found": "Launch"})


# --------------------------------------------------------------------------- #
# A filter chain is uninspectable, never active content (§4.2.5 before step 6).
# --------------------------------------------------------------------------- #

_FILTER_CHAINS: tuple[tuple[str, bytes], ...] = (
    (
        "an /ObjStm chain hiding /Launch",
        b"1 0 obj\n<</Type/ObjStm/N 1/First 6/Filter[/ASCII85Decode/FlateDecode]>>\nstream\n"
        + _flate(b"2 0 <</S/Launch>>")
        + b"\nendstream\nendobj",
    ),
    (
        "a chain on an ordinary stream hiding /JavaScript",
        b"1 0 obj\n<</Filter[/FlateDecode/DCTDecode]>>\nstream\n"
        + _flate(b"4 0 <</S/JavaScript>>")
        + b"\nendstream\nendobj",
    ),
)


@pytest.mark.parametrize(("label", "body"), _FILTER_CHAINS, ids=[c[0] for c in _FILTER_CHAINS])
def test_a_filter_chain_answers_uninspectable_not_active_content(label: str, body: bytes) -> None:
    """A chain is a stream this gate did not decode, so what it does or does not
    contain is not something the refusal may claim to know."""
    rejection = _rejects(fixtures.pdf_document(body), label)
    assert rejection.code == "PDF_UNINSPECTABLE", label
    assert rejection.details == fixtures.INFLATE_DETAILS, label


def test_a_chain_outranks_a_forbidden_token_in_the_raw_bytes() -> None:
    """Step 5 decides before step 6 even when step 6 has something to say: the
    file carries `/JavaScript` in plain sight *and* a stream the gate could not
    decode, and "I could not look" is the honest answer of the two."""
    raw = fixtures.pdf_document(
        b"1 0 obj\n<</Type/Action/S/JavaScript>>\nendobj\n"
        + b"2 0 obj\n<</Filter[/FlateDecode/DCTDecode]>>\nstream\n"
        + _flate(b"synthetic")
        + b"\nendstream\nendobj"
    )
    assert b"/JavaScript" in raw
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


# --------------------------------------------------------------------------- #
# The ratio's denominator is what zlib consumed (§4.2.3).
# --------------------------------------------------------------------------- #


def test_padding_after_the_deflate_data_cannot_lift_the_ratio_cap() -> None:
    """Trailing bytes a decompressor never reads are not compression. Counting
    them would let any bomb buy its way under the cap by growing its own body."""
    ratio = storage.PDF_MAX_INFLATE_RATIO
    body, inflated = fixtures.flate_stream_at_exact_ratio(ratio + 1)
    padded = body + b"A" * len(body)
    assert inflated <= ratio * len(padded), "padding makes the naive ratio look safe"
    raw = fixtures.pdf_document(
        fixtures.pdf_stream_object(1, b"/Filter/FlateDecode", padded)
    )
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


def test_a_bomb_stops_at_its_allowance_instead_of_inflating_in_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bound binds *during* the inflate: a 1000:1 stream must be refused
    having produced about its 100:1 allowance, not its whole 8 MiB.

    Measured at the only place the output really exists — the chunks handed to
    the name scanner — so the assertion cannot pass on a bound that is merely
    checked afterwards.
    """
    body = _flate(b"\x00" * (8 << 20))
    fed: list[int] = []
    original = storage._ChunkNameScanner

    class Counting(original):  # type: ignore[valid-type,misc]
        def feed(self, chunk: bytes) -> None:
            fed.append(len(chunk))
            super().feed(chunk)

    monkeypatch.setattr(storage, "_ChunkNameScanner", Counting)
    raw = fixtures.pdf_document(fixtures.pdf_stream_object(1, b"/Filter/FlateDecode", body))
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"
    allowance = storage.PDF_MAX_INFLATE_RATIO * len(body)
    assert sum(fed) <= allowance + storage._PDF_INFLATE_CHUNK, "the loop ran past its allowance"
    assert sum(fed) < (8 << 20), "the whole bomb was inflated before the refusal"


def test_exactly_one_hundred_to_one_is_inside_the_bound() -> None:
    """Strictly greater is over: the boundary itself is accepted, and the first
    ratio past it is not. Both bodies are pure deflate data — no padding — so
    the denominator is unambiguous."""
    ratio = storage.PDF_MAX_INFLATE_RATIO
    body, inflated = fixtures.flate_stream_at_exact_ratio(ratio)
    assert inflated == ratio * len(body)
    _accepts(fixtures.pdf_document(fixtures.pdf_stream_object(1, b"/Filter/FlateDecode", body)))

    over, inflated_over = fixtures.flate_stream_at_exact_ratio(ratio + 1)
    assert inflated_over == (ratio + 1) * len(over)
    raw = fixtures.pdf_document(fixtures.pdf_stream_object(1, b"/Filter/FlateDecode", over))
    assert _rejects(raw).code == "PDF_UNINSPECTABLE"


# --------------------------------------------------------------------------- #
# The 50 MiB total is a ceiling, not a fence one byte short of it (§4.2.3).
# --------------------------------------------------------------------------- #


def test_a_total_landing_exactly_on_the_budget_is_not_refused() -> None:
    """Driven straight at the inflater with the real 52 428 800, which is the
    only way to put a file exactly on the boundary without building one: the
    budget is inclusive, so a stream whose last byte is the 52 428 800th is
    inspected rather than refused for having left no room."""
    inflated = 4096
    body = fixtures.pdf_ratio_safe_stream(inflated, storage.PDF_MAX_INFLATE_RATIO)
    found = storage._NameFindings()
    exact = storage.PDF_MAX_INFLATED_BYTES - inflated
    assert storage._inflate_and_scan(body, found, exact) == storage.PDF_MAX_INFLATED_BYTES
    with pytest.raises(DocumentRejected) as caught:
        storage._inflate_and_scan(body, found, exact + 1)
    assert caught.value.code == "PDF_UNINSPECTABLE"


def test_the_total_budget_is_inclusive_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same boundary through `validate_upload`, with the budget scaled down
    so the file stays small: two streams summing to exactly the budget are
    accepted, a third byte over it is not."""
    monkeypatch.setattr(storage, "PDF_MAX_INFLATED_BYTES", 1 << 20)
    half = fixtures.pdf_ratio_safe_stream(1 << 19, storage.PDF_MAX_INFLATE_RATIO)
    objects = [fixtures.pdf_stream_object(n, b"/Filter/FlateDecode", half) for n in (1, 2)]
    _accepts(fixtures.pdf_document(b"\n".join(objects)))

    objects.append(fixtures.pdf_stream_object(3, b"/Filter/FlateDecode", _flate(b"A")))
    assert _rejects(fixtures.pdf_document(b"\n".join(objects))).code == "PDF_UNINSPECTABLE"


# --------------------------------------------------------------------------- #
# The chunked name scan sees exactly what a contiguous one sees (§4.2.2).
# --------------------------------------------------------------------------- #

#: Samples chosen around :data:`storage._PDF_NAME_CARRY`: a name at least that
#: long cannot decode to any forbidden class however its escapes are written, so
#: its content no longer matters — but its *end* does, because the bytes after
#: the boundary are the same name and must not be read as a fresh token.
#: `/Encrypt` is last in its sample because the contiguous scan stops at it.
_SCAN_SAMPLES: tuple[bytes, ...] = (
    b"/Type/Page/Launch 2 0 R",
    b"/J#61vaScript",
    b"/J#61va#53cript",
    b"/a#zz/J#61vaScript",
    b"/" + b"A" * 70 + b"#4A /Launch",
    b"/" + b"A" * 70 + b"#4",
    b"/" + b"A" * 70 + b"#zz /Launch",
    b"/" + b"B" * 200 + b"/AA",
    b"/" + b"C" * 64 + b"#41#42#43 /EmbeddedFile",
    b"/22-rdf-syntax-ns#/Type",
    b"http://www.w3.org/1999/02/22-rdf-syntax-ns# /Launch",
    b"/Type/Catalog/Encrypt",
    b"/AAPL/JSON/Launcher",
    b"2 0 obj<</S/SubmitForm>>endobj",
)


def _contiguous(data: bytes) -> tuple[bool, bytes | None]:
    found = storage._NameFindings()
    storage._scan_names(data, found)
    return found.encrypted, found.active_name


def _chunked(data: bytes, size: int) -> tuple[bool, bytes | None]:
    found = storage._NameFindings()
    scanner = storage._ChunkNameScanner(found)
    for start in range(0, len(data), size):
        scanner.feed(data[start : start + size])
    scanner.finish()
    return found.encrypted, found.active_name


@pytest.mark.parametrize("sample", _SCAN_SAMPLES, ids=range(len(_SCAN_SAMPLES)))
@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 16, 63, 64, 65, 71, 128])
def test_the_chunked_name_scan_matches_the_contiguous_one(sample: bytes, size: int) -> None:
    assert _chunked(sample, size) == _contiguous(sample), (sample, size)


def test_a_name_split_across_a_chunk_boundary_ends_where_it_ends() -> None:
    """The case the carry exists for: an over-long name's own bytes are not read
    as a fresh token — whatever escapes they hold — and the *next* name after it
    still is. A malformed escape inside it is a literal, not a refusal."""
    long_name = b"/" + b"A" * 70
    assert len(long_name) > storage._PDF_NAME_CARRY
    for size in (1, 8, 64, 70, 71, 72):
        assert _chunked(long_name + b"#4A/Launch", size)[1] == b"Launch", size
        assert _chunked(long_name + b"#zz", size) == (False, None), size
        assert _chunked(long_name + b"#4", size) == (False, None), size
        assert _chunked(long_name + b"#zz/Launch", size)[1] == b"Launch", size


def test_active_content_after_a_very_long_name_inside_an_objstm_is_found() -> None:
    """The same property end to end, across a real inflate chunk boundary: a
    name longer than the chunk is followed by `/Launch` in the *next* chunk.

    The noise tail is what keeps the stream inside the 100:1 ratio — 70 KiB of
    one repeated byte compresses far past it on its own — so what the test
    measures is the scan and not the bound.
    """
    payload = b"2 0 <</" + b"A" * 70_000 + b" /Launch>>" + fixtures.flate_ballast(2048)
    assert len(payload) > storage._PDF_INFLATE_CHUNK, "the name has to straddle a chunk"
    body = _flate(payload)
    assert len(payload) <= storage.PDF_MAX_INFLATE_RATIO * len(body), "inside the ratio"
    raw = fixtures.pdf_document(
        fixtures.pdf_stream_object(1, b"/Type/ObjStm/N 1/First 6/Filter/FlateDecode", body)
    )
    rejection = _rejects(raw)
    assert (rejection.code, rejection.details) == ("PDF_ACTIVE_CONTENT", {"found": "Launch"})


# --------------------------------------------------------------------------- #
# An `/ObjStm` is never exempted from the predictor rule (§4.2.5).
# --------------------------------------------------------------------------- #

#: Each case declares `/Type /ObjStm` *and* wears the clothes of a stream whose
#: predictor this gate tolerates. The exemption exists because every producer
#: writes a predictor on a cross-reference stream or an image XObject, whose
#: inflated bytes are still scanned; it was never meant to cover an `/ObjStm`,
#: whose inflated bytes **are** the object graph the scan has to read. Reading
#: `/Subtype` before noticing `/Type /ObjStm` is the fail-open: the stream is
#: inflated, the predictor is not undone, and whatever the de-predicted bytes
#: say goes unseen.
_OBJSTM_WEARING_AN_EXEMPTION: tuple[tuple[str, bytes], ...] = (
    (
        "an object stream also claiming /Subtype /Image",
        b"1 0 obj\n<</Type/ObjStm/Subtype/Image/N 1/First 6/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 12/Columns 5>>>>\nstream\n"
        + _flate(b"2 0 <</T/P>>")
        + b"\nendstream\nendobj",
    ),
    (
        "an object stream claiming /Subtype /Image with a TIFF predictor",
        b"1 0 obj\n<</Type/ObjStm/Subtype/Image/N 1/First 6/Filter/FlateDecode"
        b"/DecodeParms<</Predictor 2/Colors 1/BitsPerComponent 8/Columns 5>>>>\nstream\n"
        + _flate(b"2 0 <</T/P>>")
        + b"\nendstream\nendobj",
    ),
)


@pytest.mark.parametrize(
    ("label", "body"),
    _OBJSTM_WEARING_AN_EXEMPTION,
    ids=[c[0] for c in _OBJSTM_WEARING_AN_EXEMPTION],
)
def test_an_objstm_is_refused_whatever_else_its_dictionary_claims(label: str, body: bytes) -> None:
    assert _rejects(fixtures.pdf_document(body), label).code == "PDF_UNINSPECTABLE", label


# --------------------------------------------------------------------------- #
# A numeric token is bounded before it is converted (§4.2.5).
# --------------------------------------------------------------------------- #

#: Every `/DecodeParms` key this gate reads a number from. A digit string long
#: enough to pass CPython's own `int()` limit is file input like any other, so
#: each one has to answer `PDF_UNINSPECTABLE` rather than raise `ValueError` out
#: of the module as a 500.
_PREDICTOR_PARAM_KEYS: tuple[bytes, ...] = tuple(storage._PDF_PREDICTOR_PARAMS)

#: Comfortably past `sys.int_info.str_digits_check_threshold` (4 300).
_OVERSIZED_DIGITS = b"9" * 5_000


def _xref_with_parms(parms: bytes) -> bytes:
    return fixtures.pdf_document(
        b"1 0 obj\n<</Type/XRef/W[1 2 1]/Size 4/Filter/FlateDecode"
        b"/DecodeParms<<" + parms + b">>>>\nstream\n"
        b"" + _flate(b"\x02\x00\x00\x00\x00" * 4) + b"\nendstream\nendobj"
    )


def test_every_decodeparms_number_this_gate_reads_is_covered() -> None:
    """The case list below is the whole parameter table, so a new entry cannot
    be added with an unbounded conversion behind it."""
    assert set(_PREDICTOR_PARAM_KEYS) == {
        b"Predictor",
        b"Colors",
        b"BitsPerComponent",
        b"Columns",
        b"EarlyChange",
    }


@pytest.mark.parametrize(
    "key", _PREDICTOR_PARAM_KEYS, ids=[k.decode() for k in _PREDICTOR_PARAM_KEYS]
)
def test_an_oversized_numeric_token_is_refused_not_raised(key: bytes) -> None:
    """A 5 000-digit value under any parameter key: refused, never a
    `ValueError`. `/Predictor` is the one that reaches `int()` first, and the
    rest are reached by the parameter sweep behind it, so each needs a valid
    `/Predictor` beside it to be read at all."""
    parms = b"/Predictor 12" if key != b"Predictor" else b""
    parms += b"/" + key + b" " + _OVERSIZED_DIGITS
    assert _rejects(_xref_with_parms(parms), key.decode()).code == "PDF_UNINSPECTABLE"


def test_a_long_run_of_leading_zeros_is_still_the_value_it_writes() -> None:
    """The bound is on the number, not on the token: `0...05` is five, however
    many zeros it is padded with, and an xref stream with a predictor this gate
    recognises is still accepted."""
    _accepts(_xref_with_parms(b"/Predictor 12/Columns " + b"0" * 5_000 + b"5"))


def test_the_numeric_reader_refuses_an_oversized_token_rather_than_converting() -> None:
    """The bound sits in the reader itself, so every caller gets it: an
    oversized token answers None instead of reaching `int()`, where CPython's
    own digit limit would raise. The two conversions in this module go through
    it, which is what keeps that true as more are added."""
    assert storage._pdf_integer(_OVERSIZED_DIGITS) is None
    assert storage._pdf_integer(b"0" * 5_000 + b"5") == 5
    assert storage._pdf_integer(b"12") == 12
    assert storage._pdf_integer(b"0") == 0
    assert storage._pdf_integer(b"-1") is None
    assert storage._pdf_integer(b"1 0 R") is None
    assert storage._pdf_integer(storage._PDF_INDIRECT_ITEM) is None


# --------------------------------------------------------------------------- #
# Cost is still bounded by construction.
# --------------------------------------------------------------------------- #


def test_the_scan_stays_linear_on_a_file_of_many_tiny_streams() -> None:
    """100 000 stream objects in one file: every dictionary is classified from
    the end of the previous body, so the regions this scan tokenizes are
    disjoint and the whole file is still one pass. A per-stream window that
    re-read its 64 KiB would be quadratic here and would not finish."""
    one = b"%d 0 obj\n<</Length 4>>\nstream\nabcd\nendstream\nendobj\n"
    objects = b"".join(one % number for number in range(1, 100_001))
    raw = fixtures.pdf_document(objects)
    assert len(raw) <= PDF_CAP and raw.count(b"endstream") == 100_000
    _accepts(raw)


# --------------------------------------------------------------------------- #
# The filter allowlist (§4.2.5 step 5, W6-I1).
# --------------------------------------------------------------------------- #
#
# Step 5 and this module's own docstring both say an unknown filter is
# `PDF_UNINSPECTABLE`. The accounting alone did not deliver that: it watches
# `/FlateDecode`, `/Fl` and `/ObjStm`, so a stream whose single filter is some
# *other* name carried no watched token, was counted as accounted for, and the
# file was accepted with a body nothing had looked into. The allowlist below is
# the rule stated positively — Flate is inflated, the four image codecs are
# waved through beside `/Subtype /Image`, a stream with no `/Filter` keeps being
# read raw, and every other name is refused.


def _stream(dictionary: bytes, body: bytes = b"synthetic-opaque") -> bytes:
    """A one-object PDF whose only stream carries `dictionary` in front of it."""
    return fixtures.pdf_document(fixtures.pdf_stream_object(1, dictionary, body))


#: `/JS <</S/JavaScript>>` written as ASCII hex. A reader decodes it and finds an
#: action; this gate decodes nothing of the kind, which is exactly why it may not
#: call the stream inspected. Hex digits and spaces only, so the bytes cannot be
#: read as a name token and the refusal can only be about the filter.
_HEX_ENCODED_JS = b"/JS <</S/JavaScript>>".hex().upper().encode("ascii")


def test_the_hex_encoded_action_body_carries_no_name_token_of_its_own() -> None:
    """So every refusal below is about the filter and nothing else."""
    assert b"/" not in _HEX_ENCODED_JS
    assert fixtures.name_clean(_HEX_ENCODED_JS)


#: Every non-Flate filter name on a plain stream — the full codec names, the
#: inline-image abbreviations, `/Crypt` and an invented one. None of these bodies
#: holds an active-content token of its own (the hex body *encodes* one, which is
#: the point), so `PDF_UNINSPECTABLE` is the only verdict any of them can get.
_REFUSED_FILTERS: tuple[tuple[str, bytes, bytes], ...] = (
    ("/ASCIIHexDecode over a hex-encoded /JS action", b"/Filter/ASCIIHexDecode", _HEX_ENCODED_JS),
    ("/ASCII85Decode", b"/Filter/ASCII85Decode", b"synthetic-opaque"),
    ("/LZWDecode", b"/Filter/LZWDecode", b"synthetic-opaque"),
    ("/RunLengthDecode", b"/Filter/RunLengthDecode", b"synthetic-opaque"),
    ("an invented filter name", b"/Filter/FooDecode", b"synthetic-opaque"),
    ("/AHx", b"/Filter/AHx", _HEX_ENCODED_JS),
    ("/A85", b"/Filter/A85", b"synthetic-opaque"),
    ("/LZW", b"/Filter/LZW", b"synthetic-opaque"),
    ("/RL", b"/Filter/RL", b"synthetic-opaque"),
    ("/Crypt", b"/Filter/Crypt", b"synthetic-opaque"),
    # The allowlist compares *decoded* names, so an escape cannot sneak a
    # refused name past it — `/ASCII#48exDecode` is `/ASCIIHexDecode`.
    ("a name-escaped /ASCIIHexDecode", b"/Filter/ASCII#48exDecode", _HEX_ENCODED_JS),
    # An image codec is only waved through beside `/Subtype /Image`; on a plain
    # stream it is a transformation this gate carries out no part of.
    ("/DCTDecode with no /Subtype", b"/Filter/DCTDecode", b"synthetic-opaque"),
    ("/JPXDecode with no /Subtype", b"/Filter/JPXDecode", b"synthetic-opaque"),
    ("/CCITTFaxDecode with no /Subtype", b"/Filter/CCITTFaxDecode", b"synthetic-opaque"),
    ("/JBIG2Decode with no /Subtype", b"/Filter/JBIG2Decode", b"synthetic-opaque"),
    (
        "/DCTDecode on another subtype",
        b"/Type/XObject/Subtype/Form/Filter/DCTDecode",
        b"synthetic-opaque",
    ),
    (
        "/DCTDecode whose /Subtype is indirect",
        b"/Type/XObject/Subtype 2 0 R/Filter/DCTDecode",
        b"synthetic-opaque",
    ),
    # `/DCT` and `/CCF` are the inline-image abbreviations of two of the codecs.
    # An inline image is not a stream, so as a stream `/Filter` they are a name
    # no producer writes: only the full codec names are on the allowlist.
    (
        "the /DCT abbreviation on an image",
        b"/Type/XObject/Subtype/Image/Filter/DCT",
        b"synthetic-opaque",
    ),
    (
        "the /CCF abbreviation on an image",
        b"/Type/XObject/Subtype/Image/Filter/CCF",
        b"synthetic-opaque",
    ),
    # `/DecodeParms` may not turn a refused filter into an accepted one: the
    # parameters are read only where the filter is one this gate carries out.
    (
        "/LZWDecode on an image, with parameters this gate can read",
        (
            b"/Type/XObject/Subtype/Image/Filter/LZWDecode"
            b"/DecodeParms<</Predictor 12/Columns 5>>"
        ),
        b"synthetic-opaque",
    ),
    (
        "an image codec chained with itself",
        b"/Type/XObject/Subtype/Image/Filter[/DCTDecode/DCTDecode]",
        b"synthetic-opaque",
    ),
    (
        "an image codec beside an external body",
        b"/Type/XObject/Subtype/Image/Filter/DCTDecode/F(synthetic.jpg)",
        b"synthetic-opaque",
    ),
    # The existing rule, restated against an image codec: an object stream this
    # gate cannot inflate is refused whatever else its dictionary claims.
    (
        "an /ObjStm wearing an image codec",
        b"/Type/ObjStm/Subtype/Image/N 1/First 6/Filter/DCTDecode",
        b"synthetic-opaque",
    ),
)


@pytest.mark.parametrize(
    ("label", "dictionary", "body"), _REFUSED_FILTERS, ids=[c[0] for c in _REFUSED_FILTERS]
)
def test_a_filter_outside_the_allowlist_is_refused(
    label: str, dictionary: bytes, body: bytes
) -> None:
    rejection = _rejects(_stream(dictionary, body), label)
    assert rejection.code == "PDF_UNINSPECTABLE", label
    assert rejection.details == fixtures.INFLATE_DETAILS, label


#: The other side of the same rule. Each of these is a real shape a producer
#: writes: an image XObject whose codec this gate deliberately does not decode,
#: with `/Subtype /Image` as the deciding key and `/Type /XObject` optional.
_ACCEPTED_IMAGE_CODECS: tuple[tuple[str, bytes], ...] = (
    ("/DCTDecode with /Type /XObject", b"/Type/XObject/Subtype/Image/Filter/DCTDecode"),
    ("/DCTDecode without /Type", b"/Subtype/Image/Width 2/Height 2/Filter/DCTDecode"),
    ("/JPXDecode", b"/Type/XObject/Subtype/Image/Filter/JPXDecode"),
    ("/CCITTFaxDecode", b"/Type/XObject/Subtype/Image/Filter/CCITTFaxDecode"),
    ("/JBIG2Decode", b"/Type/XObject/Subtype/Image/Filter/JBIG2Decode"),
    # A one-element array is how a producer writes a bare name, exactly as Flate
    # already accepts one; a second element would be a chain and is refused above.
    ("a one-element filter array", b"/Type/XObject/Subtype/Image/Filter[/DCTDecode]"),
    # DCT and JPX ignore `/DecodeParms` altogether, so carrying one changes
    # nothing about what this gate did or did not decode.
    (
        "/DCTDecode beside /DecodeParms",
        b"/Type/XObject/Subtype/Image/Filter/DCTDecode/DecodeParms<</ColorTransform 0>>",
    ),
    (
        "/CCITTFaxDecode beside its own parameters",
        (
            b"/Type/XObject/Subtype/Image/Filter/CCITTFaxDecode"
            b"/DecodeParms<</K -1/Columns 1728/Rows 2>>"
        ),
    ),
    # Decoded on this side too: `/DCTD#65code` is `/DCTDecode`.
    ("a name-escaped /DCTDecode", b"/Type/XObject/Subtype/Image/Filter/DCTD#65code"),
)


@pytest.mark.parametrize(
    ("label", "dictionary"), _ACCEPTED_IMAGE_CODECS, ids=[c[0] for c in _ACCEPTED_IMAGE_CODECS]
)
def test_an_image_codec_beside_subtype_image_is_accepted(label: str, dictionary: bytes) -> None:
    _accepts(_stream(dictionary), label)


# --------------------------------------------------------------------------- #
# `/Filter null` is no filter at all (ISO 32000-1 §7.3.7).
# --------------------------------------------------------------------------- #
#
# "A dictionary entry whose value is the null object shall be treated the same
# as if the entry does not exist." So `/Filter null` says what an absent
# `/Filter` says — nothing was encoded — and the raw body behind it is already
# read by the file-wide name scan. An empty array is the same statement written
# the other way: a filter array applies its elements in order, and there are
# none. These are shapes real producers write, and the first cut of the
# allowlist refused all of them (W6-I1 fix 1).

#: Each of these is "no filter", so each must be accepted on a benign body.
_NULL_FILTERS: tuple[tuple[str, bytes], ...] = (
    ("/Filter null", b"/Filter null"),
    ("/Filter null beside /Length", b"/Length 16/Filter null"),
    ("an empty filter array", b"/Filter[]"),
    ("an array holding only null", b"/Filter[null]"),
    ("an array holding only null, spaced", b"/Filter [ null ]"),
    # The deciding key for an image codec is `/Subtype`, but a null filter needs
    # no codec at all: an image whose body was never encoded reads raw like any
    # other unencoded stream.
    ("/Filter null on an image", b"/Subtype/Image/Filter null"),
    ("an empty filter array on an image", b"/Type/XObject/Subtype/Image/Filter[]"),
)


@pytest.mark.parametrize(("label", "dictionary"), _NULL_FILTERS, ids=[c[0] for c in _NULL_FILTERS])
def test_a_null_filter_is_read_as_no_filter_at_all(label: str, dictionary: bytes) -> None:
    _accepts(_stream(dictionary), label)


@pytest.mark.parametrize(("label", "dictionary"), _NULL_FILTERS, ids=[c[0] for c in _NULL_FILTERS])
def test_a_null_filter_does_not_stop_the_raw_body_being_scanned(
    label: str, dictionary: bytes
) -> None:
    """Accepting "no filter" is only sound because those bytes were read: the same
    dictionary over a body carrying a raw `/JS` is `PDF_ACTIVE_CONTENT`, the
    verdict a stream with no `/Filter` has always got."""
    rejection = _rejects(_stream(dictionary, b"2 0 <</S/JS>>"), label)
    assert rejection.code == "PDF_ACTIVE_CONTENT", label
    assert rejection.details == {"found": "JS"}, label


#: The other side: `null` buys nothing for a filter this gate still cannot carry
#: out, and it is not a name, so `/null` is refused like any other invented one.
_NULL_STAYS_REFUSED: tuple[tuple[str, bytes], ...] = (
    ("null in front of a refused filter", b"/Filter[null/ASCIIHexDecode]"),
    ("null behind a refused filter", b"/Filter[/ASCIIHexDecode null]"),
    ("null in front of Flate", b"/Filter[null/FlateDecode]"),
    ("two nulls are still two elements", b"/Filter[null null]"),
    ("a name literally called /null", b"/Filter/null"),
    ("an image codec with a null beside it", b"/Subtype/Image/Filter[null/DCTDecode]"),
    # An object stream is refused for being an uninflatable container, which is
    # exactly what "no filter" leaves it as.
    ("an /ObjStm whose filter is null", b"/Type/ObjStm/N 1/First 6/Filter null"),
    ("an /ObjStm whose filter array is empty", b"/Type/ObjStm/N 1/First 6/Filter[]"),
)


@pytest.mark.parametrize(
    ("label", "dictionary"), _NULL_STAYS_REFUSED, ids=[c[0] for c in _NULL_STAYS_REFUSED]
)
def test_a_null_beside_a_refused_filter_changes_nothing(label: str, dictionary: bytes) -> None:
    rejection = _rejects(_stream(dictionary), label)
    assert rejection.code == "PDF_UNINSPECTABLE", label
    assert rejection.details == fixtures.INFLATE_DETAILS, label


def test_the_null_forms_are_classified_as_no_filter() -> None:
    """The three shapes §7.3.7 makes equivalent to an absent entry, pinned on the
    classifier itself. `null` is a keyword, not a name, so it can never collide
    with the name `/null` one entry below."""
    assert storage._filter_kind({b"Filter": b"null"}) == storage._FILTER_NONE
    assert storage._filter_kind({b"Filter": []}) == storage._FILTER_NONE
    assert storage._filter_kind({b"Filter": [b"null"]}) == storage._FILTER_NONE
    assert storage._filter_kind({b"Filter": b"/null"}) == storage._FILTER_REFUSE
    assert storage._filter_kind({b"Filter": [b"null", b"null"]}) == storage._FILTER_REFUSE
    assert storage._filter_kind({b"Filter": [b"null", b"/FlateDecode"]}) == storage._FILTER_REFUSE
    # `null` is not a watched name, so a stream that writes one still accounts
    # for exactly the zero Flate and zero `/ObjStm` tokens it carries.
    assert storage._PDF_NULL not in storage._PDF_WATCHED_NAMES
    assert storage._watched_names_in([b"/Filter", [b"null"]]) == 0


#: Results the allowlist must not change, each one a rule that already held.
_ALLOWLIST_CONTROLS: tuple[tuple[str, bytes, str | None], ...] = (
    ("no filter at all", b"1 0 obj\n<</Length 16>>\nstream\nsynthetic-opaque\nendstream\nendobj",
     None),
    (
        "a benign Flate stream",
        b"1 0 obj\n<</Filter/FlateDecode>>\nstream\n"
        + _flate(b"synthetic page content")
        + b"\nendstream\nendobj",
        None,
    ),
    (
        "a Flate stream hiding /JS",
        b"1 0 obj\n<</Filter/FlateDecode>>\nstream\n"
        + _flate(b"2 0 <</S/JS>>")
        + b"\nendstream\nendobj",
        "PDF_ACTIVE_CONTENT",
    ),
    (
        "a Flate filter written with an escape",
        b"1 0 obj\n<</Filter/Flat#65Decode>>\nstream\n"
        + _flate(b"2 0 <</S/JS>>")
        + b"\nendstream\nendobj",
        "PDF_ACTIVE_CONTENT",
    ),
    (
        "a chain ending in Flate",
        b"1 0 obj\n<</Filter[/ASCII85Decode/FlateDecode]>>\nstream\n"
        + _flate(b"synthetic")
        + b"\nendstream\nendobj",
        "PDF_UNINSPECTABLE",
    ),
    (
        "an indirect /Filter",
        b"1 0 obj\n<</Filter 2 0 R>>\nstream\n" + _flate(b"synthetic") + b"\nendstream\nendobj",
        "PDF_UNINSPECTABLE",
    ),
    (
        "an /ObjStm with /LZWDecode",
        (
            b"1 0 obj\n<</Type/ObjStm/N 1/First 6/Filter/LZWDecode>>\n"
            b"stream\nsynthetic-opaque\nendstream\nendobj"
        ),
        "PDF_UNINSPECTABLE",
    ),
)


@pytest.mark.parametrize(
    ("label", "body", "code"), _ALLOWLIST_CONTROLS, ids=[c[0] for c in _ALLOWLIST_CONTROLS]
)
def test_the_allowlist_leaves_every_existing_verdict_where_it_was(
    label: str, body: bytes, code: str | None
) -> None:
    raw = fixtures.pdf_document(body)
    if code is None:
        _accepts(raw, label)
    else:
        assert _rejects(raw, label).code == code, label


def test_the_allowlist_is_exactly_the_names_it_documents() -> None:
    """The two sets, asserted as data: a name added to either is a decision about
    what this gate claims to have decoded, and has to be made here as well."""
    assert storage._PDF_FLATE_NAMES == {b"FlateDecode", b"Fl"}
    assert storage._PDF_IMAGE_CODEC_NAMES == {
        b"DCTDecode",
        b"JPXDecode",
        b"CCITTFaxDecode",
        b"JBIG2Decode",
    }
    # The image codecs are *not* watched names: an image stream is skipped rather
    # than inflated, so there is no "did I inflate every one of these" question to
    # answer about them, and the Flate/ObjStm counts the accounting compares are
    # the same ones they were.
    assert storage._PDF_WATCHED_NAMES == {b"FlateDecode", b"Fl", b"ObjStm"}
    # And the classifier's four answers, driven on dictionaries directly so that
    # each one is pinned to a shape rather than to a whole file's verdict.
    image = {b"Subtype": b"/Image"}
    assert storage._filter_kind({}) == storage._FILTER_NONE
    assert storage._filter_kind({b"Filter": b"/FlateDecode"}) == storage._FILTER_FLATE
    assert storage._filter_kind({b"Filter": b"/Fl"}) == storage._FILTER_FLATE
    assert storage._filter_kind({b"Filter": b"/DCTDecode", **image}) == storage._FILTER_IMAGE
    assert storage._filter_kind({b"Filter": [b"/DCTDecode"], **image}) == storage._FILTER_IMAGE
    assert storage._filter_kind({b"Filter": b"/DCTDecode"}) == storage._FILTER_REFUSE
    assert storage._filter_kind({b"Filter": b"/LZWDecode", **image}) == storage._FILTER_REFUSE
    assert storage._filter_kind({b"Filter": storage._PDF_INDIRECT_ITEM}) == storage._FILTER_REFUSE
    assert (
        storage._filter_kind({b"Filter": [b"/FlateDecode", b"/DCTDecode"]})
        == storage._FILTER_REFUSE
    )


# --------------------------------------------------------------------------- #
# The real-PDF control: the gate must still pass what producers actually write.
# --------------------------------------------------------------------------- #

#: Eight files from two producers — LibreOffice (`out/`, `pdfa/`) and Pillow
#: (`out/pillow-*`) — committed so this control needs nothing outside the
#: repository. They are the only binaries the document tests read: every
#: hostile fixture is still generated in code, because a refusal has to be able
#: to depend on exact bytes, while an *acceptance* is only worth something if the
#: bytes came from somewhere else.
_REAL_PDF_DIR = Path(__file__).parent / "fixtures" / "w6_real_pdfs"

REAL_PDFS: tuple[str, ...] = (
    "out/links.pdf",
    "out/page.pdf",
    "out/pillow-multi.pdf",
    "out/pillow-single.pdf",
    "out/plain.pdf",
    "out/sheet.pdf",
    "pdfa/page.pdf",
    "pdfa/plain.pdf",
)

#: The `/Filter` names each fixture writes, counted over its raw bytes. Listed
#: rather than merely measured so that the control is known to exercise both
#: branches of the allowlist: six LibreOffice files are Flate throughout, and the
#: two Pillow files carry `/DCTDecode` image XObjects and no Flate at all — the
#: case that would be refused if an image codec were not on the allowlist.
_REAL_PDF_FILTERS: dict[str, dict[str, int]] = {
    "out/links.pdf": {"FlateDecode": 5},
    "out/page.pdf": {"FlateDecode": 5},
    "out/pillow-multi.pdf": {"DCTDecode": 2},
    "out/pillow-single.pdf": {"DCTDecode": 1},
    "out/plain.pdf": {"FlateDecode": 3},
    "out/sheet.pdf": {"FlateDecode": 3},
    "pdfa/page.pdf": {"FlateDecode": 6},
    "pdfa/plain.pdf": {"FlateDecode": 4},
}

_FILTER_ENTRY = re.compile(rb"/Filter\s*/([A-Za-z0-9#]+)")


def test_the_real_pdf_fixture_set_is_exactly_these_eight_files() -> None:
    """Named rather than globbed: a fixture that went missing must fail here, not
    quietly shrink the parametrization below to seven passing cases."""
    on_disk = sorted(
        path.relative_to(_REAL_PDF_DIR).as_posix() for path in _REAL_PDF_DIR.rglob("*.pdf")
    )
    assert on_disk == sorted(REAL_PDFS)
    assert sorted(_REAL_PDF_FILTERS) == sorted(REAL_PDFS)


@pytest.mark.parametrize("name", REAL_PDFS, ids=REAL_PDFS)
def test_the_filters_each_real_pdf_uses_are_the_ones_documented(name: str) -> None:
    raw = (_REAL_PDF_DIR / name).read_bytes()
    counts: dict[str, int] = {}
    for match in _FILTER_ENTRY.finditer(raw):
        key = match.group(1).decode("ascii")
        counts[key] = counts.get(key, 0) + 1
    assert counts == _REAL_PDF_FILTERS[name], name
    assert b"/Filter" not in raw.replace(b"/Filter/", b"").replace(b"/Filter /", b""), (
        "a /Filter written as an array or an indirect reference is not covered above"
    )


@pytest.mark.parametrize("name", REAL_PDFS, ids=REAL_PDFS)
def test_every_real_pdf_is_accepted(name: str) -> None:
    """The control on the whole §4.2 gate: eight files no test wrote, each one
    accepted, byte for byte as stored."""
    raw = (_REAL_PDF_DIR / name).read_bytes()
    stored = validate_upload(raw, "application/pdf", name.replace("/", "-"))
    assert stored.content_type == "application/pdf", name
    assert stored.size_bytes == len(raw), name
    assert bytes(stored.data) == raw, name
