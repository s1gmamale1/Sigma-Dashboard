"""W5 §7: the project icon routes — authorization, the byte cap, and the two orderings.

Leonardo's half of the icon contract. Donatello's half (what the bytes *mean*) lives in
`test_w5_icons.py`; nothing here re-tests the pipeline, and nothing here inspects image
bytes. What these tests pin is the seam:

- **Authorization strictly before ingestion** — an unauthenticated, CSRF-less or
  unauthorized `PUT` carrying an oversized body is 401/403/404 and never 413, which is
  only possible if the body was never read (§7.4 steps 1-3).
- **The cap is a running count** — an honest, an absent and a lying `Content-Length` all
  end at `413 ICON_TOO_LARGE`.
- **The receipt before the version** — a retry with the same key and the now-stale
  `If-Match` replays its stored 200, because a successful `PUT` bumped the very version
  the retry carries (§7.4 step 5 before step 6).
- **"No icon" and "no access" are one response** — the same generic 404 on `GET`.

Runs on SQLite and PostgreSQL 17 through the existing `db_engine` fixture. Every image is
generated in code; the repository holds no image file. Synthetic data only.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest
from PIL import Image
from sqlalchemy import event, select

from backend.app import icons
from backend.app.models import AuditLog, DeliveryProjectIcon, User
from backend.tests.conftest import cookie_login
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)

PNG = "image/png"


# --------------------------------------------------------------------------- #
# Synthetic images. Small on purpose: the pipeline's own fixtures are Donatello's,
# and these only have to be *accepted* or *refused under one named code*.
# --------------------------------------------------------------------------- #


def png_bytes(size: tuple[int, int] = (40, 24), *, seed: int = 1) -> bytes:
    """A valid, non-uniform PNG. `seed` changes the pixels, so two fixtures differ in
    their bytes and therefore in their idempotency fingerprint."""
    image = Image.new("RGB", size)
    width, height = size
    for x in range(width):
        for y in range(height):
            image.putpixel((x, y), ((x * 7 + seed) % 256, (y * 11) % 256, (x + y + seed) % 256))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


#: The default accepted upload, built once: a PNG encode per test adds up.
ICON_PNG = png_bytes()
ICON_PNG_ALT = png_bytes(seed=9)

#: One byte over the route's cap. Zero bytes, so the fixture itself costs nothing.
OVERSIZED = b"\x89PNG\r\n\x1a\n" + b"\x00" * (icons.MAX_INPUT_BYTES + 1 - 8)


def _gif() -> bytes:
    buffer = io.BytesIO()
    Image.new("P", (8, 8)).save(buffer, format="GIF")
    return buffer.getvalue()


def _animated_png() -> bytes:
    """A two-frame APNG. The frames must differ or the encoder drops the second one and
    leaves a still image the test would pass against for the wrong reason."""
    frames = [Image.new("RGB", (8, 8), (shade * 90, 10, 10)) for shade in (1, 2)]
    buffer = io.BytesIO()
    frames[0].save(buffer, format="PNG", save_all=True, append_images=frames[1:], duration=80)
    return buffer.getvalue()


def _corrupt_png() -> bytes:
    """A valid PNG with one byte of its pixel data flipped, so a chunk CRC no longer
    matches. Offset 60 is past IHDR, so this is corruption, not a lying header."""
    raw = bytearray(png_bytes())
    raw[60] ^= 0xFF
    return bytes(raw)


# --------------------------------------------------------------------------- #
# Request helpers.
# --------------------------------------------------------------------------- #


def icon_path(project_id: int) -> str:
    return f"{PREFIX}/{project_id}/icon"


def put_icon(
    client,
    settings,
    project_id,
    body=ICON_PNG,
    *,
    actor="admin",
    if_match=None,
    key="icon-1",
    content_type=PNG,
    extra=None,
):
    sent = headers(settings, actor, key=key, if_match=if_match)
    if content_type is not None:
        sent["Content-Type"] = content_type
    sent.update(extra or {})
    return client.put(icon_path(project_id), content=body, headers=sent)


def project_version(client, settings, project_id, *, actor="admin") -> int:
    return data_of(client.get(f"{PREFIX}/{project_id}", headers=headers(settings, actor)), 200)[
        "version"
    ]


def upload(client, settings, project_id, body=ICON_PNG, *, key="icon-1", actor="admin"):
    """One successful upload against the project's current version."""
    response = put_icon(
        client,
        settings,
        project_id,
        body,
        actor=actor,
        key=key,
        if_match=project_version(client, settings, project_id, actor=actor),
    )
    return data_of(response, 200)


def _instant(value: str) -> datetime:
    """An ISO-8601 timestamp as a comparable instant, whichever way it was rendered.

    A naive value is the UTC the column stores: `utc_now()` is timezone-aware, SQLite's
    `DateTime` keeps no offset and PostgreSQL hands one back in the server's zone, so the
    same moment reaches a client in three spellings. Comparing instants is the only
    assertion that holds on both engines.
    """
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


class StatementRecorder:
    """Every statement's SQL text, so a read can be asserted *not* to select a column."""

    def __init__(self, engine):
        self.engine = engine
        self.statements: list[str] = []

    def _hook(self, _conn, _cursor, statement, *_args, **_kwargs):
        self.statements.append(statement)

    def __enter__(self):
        self.statements.clear()
        event.listen(self.engine, "before_cursor_execute", self._hook)
        return self

    def __exit__(self, *_exc):
        event.remove(self.engine, "before_cursor_execute", self._hook)
        return False


@pytest.fixture
def project(env):
    """One project owned by `admin`, with `manager` as its PM and `viewer` as a member."""
    client, db, settings = env
    row = make_project(client, settings, slug="icons")
    add_member(client, settings, row["id"], user_id(db, "manager"), kind="manager")
    add_member(client, settings, row["id"], user_id(db, "viewer"))
    return client, db, settings, row["id"]


# --------------------------------------------------------------------------- #
# The happy path and the published shape (§7.3).
# --------------------------------------------------------------------------- #


def test_an_upload_returns_the_icon_metadata_and_the_bumped_project(project):
    client, db, settings, pid = project
    before = project_version(client, settings, pid)

    body = upload(client, settings, pid)

    assert set(body) == {"icon", "project"}
    icon = body["icon"]
    assert set(icon) == {
        "version",
        "width",
        "height",
        "byte_size",
        "content_type",
        "sha256",
        "updated_at",
    }
    assert icon["version"] == 1
    assert icon["content_type"] == PNG
    # Fit within 256x256 and never upscaled: a 40x24 source is stored at 40x24.
    assert (icon["width"], icon["height"]) == (40, 24)
    # The stored row is what the response describes — the re-encoded PNG, never the
    # upload: `sha256` is the digest of the bytes `GET` would serve.
    stored = db.scalar(select(DeliveryProjectIcon).where(DeliveryProjectIcon.project_id == pid))
    assert icon["sha256"] == stored.sha256 and icon["byte_size"] == len(stored.data)
    assert stored.data != ICON_PNG  # re-encoded, not passed through
    assert stored.uploaded_by_user_id == user_id(db, "admin")

    # `project` is the plain W4 write shape, with the version this write bumped.
    assert body["project"]["version"] == before + 1
    assert "allowed_actions" not in body["project"]


def test_a_replacement_bumps_the_icon_version_and_the_project_version(project):
    client, _db, settings, pid = project
    first = upload(client, settings, pid, key="first")
    second = upload(client, settings, pid, ICON_PNG_ALT, key="second")

    assert second["icon"]["version"] == first["icon"]["version"] + 1
    assert second["project"]["version"] == first["project"]["version"] + 1
    assert second["icon"]["sha256"] != first["icon"]["sha256"]


def test_the_upload_writes_one_audit_row_naming_the_project(project):
    client, db, settings, pid = project
    upload(client, settings, pid)
    db.expire_all()
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "delivery.icon.uploaded")).all()
    assert len(rows) == 1 and rows[0].project_id == pid


# --------------------------------------------------------------------------- #
# §9 "Authorization precedes ingestion" — steps 1-3 only. `If-Match` is deliberately
# absent from this test: §7.4 checks the version *after* ingestion and replay.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("who", "expected"),
    # `inactive` authenticates as a known account and is stopped by the disabled-account
    # gate, which is a 403 — still a refusal decided before the body, which is the point.
    [("anonymous", 401), ("member", 404), ("non_member", 404), ("inactive", 403)],
)
def test_authorization_precedes_ingestion(project, who, expected):
    """The body is **larger than the cap** in every case here, so a 413 would prove the
    route had read it. Each caller must instead get the refusal their identity earns."""
    client, _db, settings, pid = project
    actor = {"member": "viewer", "non_member": "viewer2", "inactive": "inactive"}.get(who)
    sent = {"Content-Type": PNG, "Idempotency-Key": f"too-big-{who}"}
    if actor is not None:
        sent.update(headers(settings, actor))
    response = client.put(icon_path(pid), content=OVERSIZED, headers=sent)
    assert response.status_code == expected, response.text
    assert response.json()["error"]["code"] == "HTTP_ERROR"
    assert response.status_code != 413


def test_a_csrf_less_cookie_upload_is_403_without_the_body_being_read(project):
    """Step 2. The cookie session authenticates, so only the missing `X-CSRF-Token`
    decides — and it decides before any byte is consumed."""
    client, _db, settings, pid = project
    token = cookie_login(client, "admin")

    refused = client.put(
        icon_path(pid),
        content=OVERSIZED,
        headers={"Content-Type": PNG, "Idempotency-Key": "csrf-missing"},
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["message"] == "CSRF token missing or invalid"

    wrong = client.put(
        icon_path(pid),
        content=OVERSIZED,
        headers={"Content-Type": PNG, "Idempotency-Key": "csrf-wrong", "X-CSRF-Token": "nope"},
    )
    assert wrong.status_code == 403, wrong.text

    # The same request *with* the token gets through authorization and is then refused by
    # the cap — which is what proves the 403s above were not about the body.
    accepted = client.put(
        icon_path(pid),
        content=OVERSIZED,
        headers={
            "Content-Type": PNG,
            "Idempotency-Key": "csrf-ok",
            "X-CSRF-Token": token,
            "If-Match": f'"{project_version(client, settings, pid)}"',
        },
    )
    envelope(accepted, 413, code="ICON_TOO_LARGE")


# --------------------------------------------------------------------------- #
# §9 "The cap" — the running count is the enforcement.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("framing", ("declared", "chunked", "understated"))
def test_an_oversized_body_is_413_whatever_content_length_claims(project, framing):
    client, _db, settings, pid = project
    version = project_version(client, settings, pid)
    sent = headers(settings, "admin", key=f"cap-{framing}", if_match=version)
    sent["Content-Type"] = PNG
    if framing == "declared":
        content = OVERSIZED
    elif framing == "chunked":
        # An iterator makes httpx send it chunked, with no `Content-Length` at all.
        content = iter([OVERSIZED[i : i + 65536] for i in range(0, len(OVERSIZED), 65536)])
    else:
        content = iter([OVERSIZED])
        sent["Content-Length"] = "8"  # a lie; the running count is what decides

    body = envelope(client.put(icon_path(pid), content=content, headers=sent), 413, code="ICON_TOO_LARGE")
    assert body["error"]["details"] == {"max_bytes": icons.MAX_INPUT_BYTES}
    # Nothing was stored and the project was not touched.
    assert project_version(client, settings, pid) == version


def test_a_body_exactly_at_the_cap_is_not_refused_for_size(project):
    """The boundary belongs to the cap, not to the decoder: at exactly 2 MiB the request
    is ingested and then refused on *content*, which is a different code."""
    client, _db, settings, pid = project
    at_limit = ICON_PNG + b"\x00" * (icons.MAX_INPUT_BYTES - len(ICON_PNG))
    response = put_icon(
        client,
        settings,
        pid,
        at_limit,
        key="at-limit",
        if_match=project_version(client, settings, pid),
    )
    assert response.status_code != 413, response.text
    # Trailing bytes after a complete IEND are dropped by the pipeline, so this one is
    # actually accepted — the point is only that the cap did not fire at the boundary.
    assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- #
# §9 "Receipt before version" — the regression this ordering exists for.
# --------------------------------------------------------------------------- #


def test_a_retry_with_the_stale_if_match_replays_the_stored_response(project):
    client, _db, settings, pid = project
    version = project_version(client, settings, pid)
    first = put_icon(client, settings, pid, key="retry", if_match=version)
    body = data_of(first, 200)

    # The same key and the same — now necessarily stale — validator.
    replay = put_icon(client, settings, pid, key="retry", if_match=version)
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json() == first.json()
    # One icon, one version: the replay had no effect.
    assert body["icon"]["version"] == 1
    assert project_version(client, settings, pid) == version + 1


def test_a_fresh_key_with_a_stale_if_match_is_412(project):
    """The stale case proper: a new key has no receipt to replay, so the version check
    decides — and it reports the live version, which only a caller who can already see
    the project ever learns."""
    client, _db, settings, pid = project
    version = project_version(client, settings, pid)
    data_of(put_icon(client, settings, pid, key="stale-first", if_match=version), 200)

    body = envelope(
        put_icon(client, settings, pid, key="stale-second", if_match=version),
        412,
        code="VERSION_CONFLICT",
    )
    assert body["error"]["details"]["current_version"] == version + 1


def test_the_same_key_with_different_bytes_is_refused(project):
    """The body **is** the fingerprint: a different image under one key is a different
    request, not a retry."""
    client, _db, settings, pid = project
    version = project_version(client, settings, pid)
    data_of(put_icon(client, settings, pid, ICON_PNG, key="reuse", if_match=version), 200)

    envelope(
        put_icon(client, settings, pid, ICON_PNG_ALT, key="reuse", if_match=version),
        409,
        code="IDEMPOTENCY_KEY_REUSED",
    )


def test_a_keyless_upload_is_refused_before_any_version_check(project):
    """`Idempotency-Key` stays required on `PUT`, and its absence is settled before the
    version — so a keyless request can never be the stale-`If-Match` case."""
    client, _db, settings, pid = project
    response = client.put(
        icon_path(pid),
        content=ICON_PNG,
        headers={**headers(settings, "admin"), "Content-Type": PNG, "If-Match": '"999"'},
    )
    envelope(response, 400, code="IDEMPOTENCY_KEY_REQUIRED")


def test_an_upload_without_if_match_is_428(project):
    client, _db, settings, pid = project
    envelope(
        put_icon(client, settings, pid, key="no-validator"), 428, code="IF_MATCH_REQUIRED"
    )


# --------------------------------------------------------------------------- #
# §9 "DELETE pair".
# --------------------------------------------------------------------------- #


def delete_icon(client, settings, pid, *, actor="admin", if_match=None, key=None):
    return client.delete(icon_path(pid), headers=headers(settings, actor, key=key, if_match=if_match))


def test_a_keyless_delete_retry_is_412_and_a_keyed_one_replays(project):
    """Both halves of the §7.3 rule. The keyless retry's 412 is the guard that stops it
    deleting a *replacement* icon; a client that wants a 200 sends a key."""
    client, _db, settings, pid = project
    upload(client, settings, pid, key="for-delete")

    version = project_version(client, settings, pid)
    assert data_of(delete_icon(client, settings, pid, if_match=version), 200) == {"deleted": True}
    envelope(delete_icon(client, settings, pid, if_match=version), 412, code="VERSION_CONFLICT")

    # Now the keyed pair, on a fresh icon.
    upload(client, settings, pid, key="for-keyed-delete")
    version = project_version(client, settings, pid)
    first = delete_icon(client, settings, pid, if_match=version, key="del-1")
    assert data_of(first, 200) == {"deleted": True}
    replay = delete_icon(client, settings, pid, if_match=version, key="del-1")
    assert data_of(replay, 200) == {"deleted": True}
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json() == first.json()


def test_a_delete_with_no_icon_is_the_generic_404_and_does_not_bump_the_version(project):
    """After the version check, exactly like every other delete on this lane: the refusal
    is the generic 404 and the project is left untouched, so a client cannot use a delete
    to probe whether an icon exists."""
    client, _db, settings, pid = project
    version = project_version(client, settings, pid)
    response = delete_icon(client, settings, pid, if_match=version, key="missing")
    envelope(response, 404)
    assert response.json()["error"]["message"] == "Not found"
    assert project_version(client, settings, pid) == version
    # A *stale* validator still loses to the version check, which runs first.
    upload(client, settings, pid, key="after-404")
    envelope(delete_icon(client, settings, pid, if_match=version, key="stale-del"), 412,
             code="VERSION_CONFLICT")


@pytest.mark.parametrize("actor", ("viewer", "viewer2"))
def test_a_caller_without_manager_authority_cannot_delete_the_icon(project, actor):
    client, _db, settings, pid = project
    upload(client, settings, pid, key="guarded")
    version = project_version(client, settings, pid)
    envelope(delete_icon(client, settings, pid, actor=actor, if_match=version), 404)
    assert project_version(client, settings, pid) == version


# --------------------------------------------------------------------------- #
# §9 "Serve".
# --------------------------------------------------------------------------- #


def test_get_serves_the_png_with_its_guard_headers(project):
    client, db, settings, pid = project
    body = upload(client, settings, pid, key="served")
    version = project_version(client, settings, pid)

    response = client.get(icon_path(pid), headers=headers(settings, "viewer"))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == PNG
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    # The `ETag` is the **project** version, not the icon's own counter.
    assert response.headers["etag"] == f'"{version}"'
    assert body["icon"]["version"] != version
    stored = db.scalar(select(DeliveryProjectIcon).where(DeliveryProjectIcon.project_id == pid))
    assert response.content == stored.data
    assert len(response.content) == body["icon"]["byte_size"]


def test_no_access_and_no_icon_are_the_identical_404(project):
    """One response, byte for byte: a non-member learns nothing about the project, and a
    member learns nothing about whether it has an icon."""
    client, _db, settings, pid = project
    no_icon = client.get(icon_path(pid), headers=headers(settings, "viewer"))
    outsider = client.get(icon_path(pid), headers=headers(settings, "viewer2"))
    missing = client.get(icon_path(pid + 9999), headers=headers(settings, "admin"))

    for response in (no_icon, outsider, missing):
        envelope(response, 404)
        assert response.json() == no_icon.json()
        assert "etag" not in response.headers

    # And once an icon exists, the outsider's answer is unchanged.
    upload(client, settings, pid, key="hidden")
    still_hidden = client.get(icon_path(pid), headers=headers(settings, "viewer2"))
    assert still_hidden.status_code == 404
    assert still_hidden.json() == outsider.json()


# --------------------------------------------------------------------------- #
# §7.5 — every code, and the limit its `details` names.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("case", "body", "code", "status", "details"),
    [
        ("empty", b"", "ICON_EMPTY", 422, {"min_bytes": 1}),
        (
            "gif",
            _gif(),
            "ICON_UNSUPPORTED_FORMAT",
            422,
            {"allowed_formats": sorted(icons.ALLOWED_FORMATS)},
        ),
        ("corrupt", _corrupt_png(), "ICON_INVALID_IMAGE", 422, {}),
        (
            "too_wide",
            png_bytes((icons.MAX_SOURCE_SIDE + 1, 1)),
            "ICON_DIMENSIONS_EXCEEDED",
            422,
            {"max_side": icons.MAX_SOURCE_SIDE, "max_pixels": icons.MAX_SOURCE_PIXELS},
        ),
        ("animated", _animated_png(), "ICON_ANIMATED", 422, {"max_frames": 1}),
    ],
)
def test_each_rejection_carries_its_code_and_the_breached_limit(project, case, body, code, status, details):
    """`details` names the limit from `icons.py`'s constants — never decoder output and
    never a measurement of the payload, either of which would be an information channel
    out of the validator."""
    client, _db, settings, pid = project
    version = project_version(client, settings, pid)
    response = put_icon(client, settings, pid, body, key=f"bad-{case}", if_match=version)
    envelope(response, status, code=code)
    assert response.json()["error"]["details"] == details
    # A refusal stores nothing and bumps nothing.
    assert project_version(client, settings, pid) == version
    assert client.get(icon_path(pid), headers=headers(settings, "admin")).status_code == 404


def test_a_rejection_message_never_quotes_the_payload(project):
    """The message is `icons.py`'s fixed string for the code. A decoder's own text quotes
    file internals and plugin paths, and these strings are rendered to end users."""
    client, _db, settings, pid = project
    response = put_icon(
        client,
        settings,
        pid,
        _corrupt_png(),
        key="message",
        if_match=project_version(client, settings, pid),
    )
    message = response.json()["error"]["message"]
    assert message == "The icon could not be read as a valid image."
    assert "PNG" not in message and "60" not in message


# --------------------------------------------------------------------------- #
# §3.2 — the project header's `icon` field, and what it must not load.
# --------------------------------------------------------------------------- #


def test_the_header_publishes_the_icon_without_ever_loading_its_bytes(project, db_engine):
    client, _db, settings, pid = project
    before = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    assert before["icon"] is None

    body = upload(client, settings, pid, key="header")

    with StatementRecorder(db_engine) as recorder:
        after = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    icon = after["icon"]
    assert set(icon) == set(body["icon"]) | {"allowed_actions"}
    for key in set(body["icon"]) - {"updated_at"}:
        assert icon[key] == body["icon"][key], key
    # The **instant** is the same; its rendering is not, and that asymmetry is the lane's
    # existing behaviour on every delivery timestamp rather than something the icon adds.
    # The write encodes the still-aware `utc_now()` (`...Z`), while the read encodes what
    # the engine handed back: naive on SQLite, offset-aware on PostgreSQL.
    assert _instant(icon["updated_at"]) == _instant(body["icon"]["updated_at"])
    assert set(icon["allowed_actions"]) == {"icon.delete"}
    assert icon["allowed_actions"]["icon.delete"] == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }

    touched = [sql for sql in recorder.statements if "delivery_project_icons" in sql]
    assert touched, "the header read never queried the icon table"
    for sql in touched:
        assert "delivery_project_icons.data" not in sql, sql


def test_the_icon_capability_follows_authority_not_existence(project):
    """`icon.delete` is on the icon, so it is published only when there is one — and its
    `authorized` is the same manager-authority rule the write enforces."""
    client, _db, settings, pid = project
    upload(client, settings, pid, key="caps")

    for actor, expected in (("admin", True), ("manager", True), ("viewer", False)):
        detail = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, actor)), 200)
        entry = detail["icon"]["allowed_actions"]["icon.delete"]
        assert entry["authorized"] is expected, actor
        if not expected:
            # An unauthorized action never carries a reason.
            assert entry["eligible"] is None and entry["reason"] is None
        assert detail["allowed_actions"]["icon.upload"]["authorized"] is expected


# --------------------------------------------------------------------------- #
# §7.1 — the `delete_user` obligation this contract creates for the API lane.
# --------------------------------------------------------------------------- #


def test_deleting_an_icon_uploader_is_refused(project):
    """`uploaded_by_user_id` is `ON DELETE RESTRICT`, which SQLite does not enforce at
    all, so the refusal has to come from the service layer — driven here through the
    route, so the attribution the API writes is the one the guard sees."""
    client, db, settings, pid = project
    uploader = user_id(db, "manager")
    upload(client, settings, pid, key="uploader", actor="manager")

    body = envelope(
        client.delete(f"/api/v1/users/{uploader}", headers=headers(settings, "admin")),
        409,
        code="USER_HAS_DELIVERY_HISTORY",
    )
    assert "delivery_project_icon.uploaded_by_user_id" in body["error"]["details"]["references"]

    db.expire_all()
    assert db.get(User, uploader) is not None
    assert client.get(icon_path(pid), headers=headers(settings, "admin")).status_code == 200
