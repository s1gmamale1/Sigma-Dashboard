"""The output half of the download and export contract (§5.7, §8).

"Sanitized" is not an output contract. `validate_upload` already removed every path
separator, every C0/C1 control and the Windows-reserved characters from the stored name
(§4.4 steps 1-2), and this module **re-asserts it**: a byte below `0x20` reaching the
header builder is a **500**, not a silently stripped character, because a stored name
still carrying one means §4.4 did not run and the right answer is a system fault rather
than a quietly different filename.

`Content-Disposition` follows RFC 6266 with the RFC 5987/8187 `filename*` extension, and
**both halves are specified** rather than left to a library:

* `filename*=UTF-8''…` percent-encodes every byte outside `attr-char`;
* `filename="…"` is the ASCII fallback with non-ASCII codepoints **dropped** (not
  transliterated — a transliteration is a guess about a language), `"` and `\\`
  backslash-escaped, and `document<ext>` when nothing survives.
"""

from __future__ import annotations

#: RFC 5987 `attr-char`. Everything else is percent-encoded in `filename*`.
_ATTR_CHAR = frozenset(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    "!#$&+-.^_`|~"
)

#: Dropped from an archive name assembled out of a project slug (§4.4 steps 1-2): path
#: separators and the Windows-reserved set. A slug the API accepts matches
#: `^[a-z0-9][a-z0-9-]{1,79}$`, so this is a no-op for every slug it issued — it is here
#: for a row written straight into the table.
_SLUG_FORBIDDEN = frozenset('/\\<>:"|?*')

_FALLBACK_STEM = "document"


class UnsanitizedFilename(RuntimeError):
    """A stored name reached the header builder still carrying a control byte.

    Deliberately not an `HTTPException` and not a coded refusal: it means `§4.4` did not
    run on a name that is already in the database, so it must reach the platform
    middleware and become a 500 `INTERNAL_ERROR`. Carries no part of the name.
    """


def _assert_sanitized(name: str) -> None:
    for character in name:
        if ord(character) < 0x20 or ord(character) == 0x7F:
            raise UnsanitizedFilename(
                "a stored filename carries a control byte; §4.4 sanitization did not run"
            )


def _extension(name: str) -> str:
    stem, dot, extension = name.rpartition(".")
    if not dot or not stem:
        return ""
    candidate = "." + extension
    return candidate if candidate.isascii() and all(c in _ATTR_CHAR for c in extension) else ""


def _ascii_fallback(name: str) -> str:
    """Non-ASCII codepoints **dropped**, never transliterated — a transliteration is a
    guess about a language the server does not have.

    "Nothing survives" includes a name whose *stem* did not survive: `名.txt` keeps only
    `.txt`, and a `Content-Disposition` naming a bare extension is a worse answer than the
    documented fallback, so the stem becomes `document` while the extension is kept.
    """
    kept = "".join(character for character in name if 0x20 <= ord(character) < 0x7F).strip()
    if not kept or kept.strip(" .") == "":
        return _FALLBACK_STEM + _extension(name)
    stem, dot, extension = kept.rpartition(".")
    if dot and not stem.strip(" ."):
        return _FALLBACK_STEM + "." + extension
    return kept


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _percent_encode(name: str) -> str:
    out: list[str] = []
    for byte in name.encode("utf-8"):
        character = chr(byte)
        if character in _ATTR_CHAR:
            out.append(character)
        else:
            out.append(f"%{byte:02X}")
    return "".join(out)


def content_disposition(filename: str) -> str:
    """`attachment; filename="…"; filename*=UTF-8''…` for one stored name.

    Always `attachment`, never `inline`: an inline render of stored bytes from the
    app's own origin is a content channel into the session (§5.7).
    """
    _assert_sanitized(filename)
    fallback = _ascii_fallback(filename)
    return (
        f'attachment; filename="{_quote(fallback)}"; '
        f"filename*=UTF-8''{_percent_encode(filename)}"
    )


def archive_slug(slug: str) -> str:
    """A project slug as a safe component of an archive name (§8, §4.4 steps 1-2).

    Never a document title and never a stored filename: an archive name is assembled
    from constants and ids only, so no user-controlled byte reaches it at all.
    """
    kept = "".join(
        character
        for character in slug
        if ord(character) >= 0x20
        and ord(character) != 0x7F
        and character not in _SLUG_FORBIDDEN
    )
    kept = kept.replace("..", "").strip(" .")
    return kept or "project"


__all__ = ["UnsanitizedFilename", "archive_slug", "content_disposition"]
