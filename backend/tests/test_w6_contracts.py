"""W6 rows 12 and 16: the published contract, and the two new UNIQUE mappings.

Row 12 is "the contract is in sync in the same commit as the routes": the checked-in
`contracts/openapi.json` is what the app generates *now*, the `meta.limits` key set is
pinned exactly (it travels in `Envelope.meta`, which generates as `[key: string]:
unknown` and therefore gets no generated typing at all), and the `_data_version` hook is
regression-tested in both directions — a `{"project": …}` body must still resolve with
`version_key=None`, and a `{"document": …}` body must resolve **only** with
`version_key="document"`.

Row 16 is the UNIQUE handoff of §10: `test_w4_review1_fixes.py`'s gate stays green with
its `structural` set unchanged, and both new mappings are *reachable* — on PostgreSQL by
constraint name, on SQLite by column wording, asserted per engine rather than assumed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app import document_storage as storage
from backend.app.platform.delivery import concurrency
from backend.app.platform.documents import limits
from backend.app.platform.documents import routes as documents_routes
from backend.app.schemas import DeliveryErrorCode
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import create_document, decide, upload_revision

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"

#: The frozen `meta.limits` payload of §5.0, written out rather than derived, so a change
#: to the published shape is a change to this list.
EXPECTED_META_KEYS = {
    "limits",
    "request_max_bytes",
    "max_revisions_per_document",
    "max_title_length",
    "max_note_bytes",
}

DOCUMENT_ROUTES = (
    ("get", "/api/v1/platform/projects/{project_id}/documents"),
    ("post", "/api/v1/platform/projects/{project_id}/documents"),
    ("get", "/api/v1/platform/projects/{project_id}/documents/export"),
    ("get", "/api/v1/platform/projects/{project_id}/documents/{document_id}"),
    ("get", "/api/v1/platform/projects/{project_id}/documents/{document_id}/export"),
    ("get", "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions"),
    ("put", "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions"),
    (
        "get",
        "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions/{revision_id}",
    ),
    (
        "get",
        "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions/{revision_id}/content",
    ),
    (
        "post",
        "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions/{revision_id}/decision",
    ),
    (
        "post",
        "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions/{revision_id}/restore",
    ),
    ("post", "/api/v1/platform/projects/{project_id}/documents/{document_id}/archive"),
    ("post", "/api/v1/platform/projects/{project_id}/documents/{document_id}/unarchive"),
)


@pytest.fixture(scope="module")
def snapshot() -> dict:
    from contracts._snapshot import openapi_document

    return openapi_document()


# --------------------------------------------------------------------------- #
# Row 12 — the contract
# --------------------------------------------------------------------------- #


def test_row12_the_checked_in_snapshot_is_what_the_app_generates_now(snapshot):
    """The Python half of `check_drift.sh`, so a missed `generate.sh` fails the suite
    rather than only the gate."""
    from contracts._snapshot import render

    checked_in = (CONTRACTS / "openapi.json").read_text(encoding="utf-8")
    assert render(snapshot) == checked_in, (
        "contracts/openapi.json is stale; run contracts/generate.sh and commit the result"
    )


def test_row12_every_documents_route_is_in_the_published_contract(snapshot):
    for method, path in DOCUMENT_ROUTES:
        assert path in snapshot["paths"], path
        assert method in snapshot["paths"][path], (method, path)


def _declared_bodies() -> list:
    return [
        route
        for route in documents_routes.router.routes
        if {"POST", "PUT"} & getattr(route, "methods", set())
        and getattr(route, "openapi_extra", None) is not None
    ]


def test_row12_no_document_write_declares_a_body_parameter():
    """`openapi_extra` puts the body in the document while the handler still declares
    none, which is what keeps "authorize before any byte is read" true (§5.4) — and, since
    round 3, what keeps containment ahead of a 422 on the two JSON writes (§3.6): FastAPI
    reads and parses a *declared* body before it solves dependencies, so no dependency can
    be ordered in front of it.

    Four routes, not two: the uploads plus `decision` and `restore`.
    """
    declared = _declared_bodies()
    assert len(declared) == 4, [route.path for route in declared]
    for route in declared:
        assert route.body_field is None, route.path
    assert {
        tuple(sorted(route.openapi_extra["requestBody"]["content"])) for route in declared
    } == {("multipart/form-data",), ("application/json",)}


def test_row12_the_two_json_writes_publish_the_schema_their_model_validates():
    """The inlined schema has to *be* the model's, or the document and the handler would
    drift — the one thing a `$ref` to a generated component used to guarantee."""
    from backend.app.platform.documents.schemas import DecisionCreate, RestoreCreate

    for constant, model in (
        (documents_routes.DECISION_REQUEST_BODY, DecisionCreate),
        (documents_routes.RESTORE_REQUEST_BODY, RestoreCreate),
    ):
        schema = constant["requestBody"]["content"]["application/json"]["schema"]
        expected = model.model_json_schema()
        expected.pop("title", None)
        assert schema == expected, model


def test_row12_the_two_upload_routes_declare_a_multipart_body_and_no_body_parameter():
    uploads = [
        route
        for route in _declared_bodies()
        if "multipart/form-data" in route.openapi_extra["requestBody"]["content"]
    ]
    assert len(uploads) == 2, [route.path for route in uploads]
    for route in uploads:
        assert route.body_field is None, route.path
        body = route.openapi_extra["requestBody"]
        assert set(body["content"]) == {"multipart/form-data"}
        schema = body["content"]["multipart/form-data"]["schema"]
        assert schema["properties"]["file"] == {
            "type": "string",
            "format": "binary",
            "description": schema["properties"]["file"]["description"],
        }
        assert "file" in schema["required"]


def _multipart_operations_from_the_snapshot(snapshot: dict) -> set[tuple[str, str]]:
    """Every `(method, path)` the snapshot declares with a `multipart/form-data` body."""
    found = set()
    for path, operations in snapshot["paths"].items():
        for method, operation in operations.items():
            content = (operation.get("requestBody") or {}).get("content") or {}
            if "multipart/form-data" in content:
                found.add((method, path))
    return found


def _client_multipart_operations() -> set[tuple[str, str]]:
    """The same set as `contracts/typescript/client.ts` carries at runtime.

    Parsed out of the source rather than imported: the client is TypeScript, and the one
    thing this test is about is that the two lists agree. The *type* of that map is
    computed from the snapshot inside the client (so a route that gains or loses a
    multipart operation is a compile error there), but nothing in Python sees that — and
    the runtime map is what the JSON client's refusal and `putBinary`'s refusal read.
    """
    import re

    source = (CONTRACTS / "typescript" / "client.ts").read_text(encoding="utf-8")
    # The declaration's own *type* contains `};` (a mapped type), so the initializer
    # starts at the `= {` that follows it and ends at the first `};` in column 1.
    body = source.split("const MULTIPART_OPERATIONS:", 1)[1].split("= {", 1)[1].split("\n};", 1)[0]
    assert "/api/" in body, body  # the shape changed; this parse is no longer meaningful
    found = set()
    for path, methods in re.findall(r'"(/api/[^"]+)":\s*\{([^}]*)\}', body):
        for method in re.findall(r"(\w+):\s*true", methods):
            found.add((method, path))
    return found


def test_row12_the_typed_client_routes_every_multipart_upload_to_its_own_helper(snapshot):
    """Finding I4: a `multipart/form-data` route is not a `putBinary` route.

    `putBinary` sends the caller's buffer under a `Content-Type` it writes itself, which
    for multipart means a header with no `boundary=` parameter and a body with no part
    framing — two independently fatal mistakes. The client therefore has dedicated
    `postMultipart`/`putMultipart` helpers, and this is the gate that stops a *new*
    multipart route from quietly inheriting the old treatment: the client's runtime map
    must name exactly the operations the snapshot declares as multipart.
    """
    declared = _multipart_operations_from_the_snapshot(snapshot)
    # Non-vacuity: W6 added exactly two, and they are the two document uploads.
    assert declared == {
        ("post", "/api/v1/platform/projects/{project_id}/documents"),
        ("put", "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions"),
    }, sorted(declared)
    assert _client_multipart_operations() == declared, sorted(
        _client_multipart_operations() ^ declared
    )


def test_row12_the_typed_client_keeps_multipart_out_of_the_raw_byte_upload_helper():
    """The type-level half of the same finding, asserted on the source.

    `contracts/typecheck.sh` proves the exclusion by compiling `typecheck.ts` (whose
    `@ts-expect-error` lines assert `putBinary(REVISIONS_ROUTE, …)` does **not**
    compile), but that gate needs `npx` and is skipped on a machine without it. This
    keeps the structural claim inside the Python suite: `ApiBinaryUploadRoute` is derived
    from the raw-byte media types, which are the binary ones *minus* multipart.
    """
    source = (CONTRACTS / "typescript" / "client.ts").read_text(encoding="utf-8")
    assert 'export type RawBinaryMediaType = Exclude<BinaryMediaType, MultipartMediaType>' in source
    upload_union = source.split("export type ApiBinaryUploadRoute = {", 1)[1].split("}[", 1)[0]
    assert "OpRawBinaryRequestBody" in upload_union
    assert "OpBinaryRequestBody<" not in upload_union
    # And the multipart helpers exist and send no Content-Type of their own.
    assert "async postMultipart" in source or "postMultipart<" in source
    assert "putMultipart<" in source
    assert "new FormData()" in source


def test_row12_the_download_declares_only_the_media_types_it_serves(snapshot):
    """`text/markdown` is a *stored* type and never a served one (§5.7), so publishing
    it would be a response media type the route cannot emit."""
    operation = snapshot["paths"][
        "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions/{revision_id}/content"
    ]["get"]
    assert set(operation["responses"]["200"]["content"]) == set(
        documents_routes.SERVED_MEDIA_TYPES
    )
    assert "text/markdown" not in operation["responses"]["200"]["content"]


def test_row12_every_new_error_code_is_in_the_published_union():
    from typing import get_args

    published = set(get_args(DeliveryErrorCode))
    for code in (
        "APPROVAL_REQUIRES_HUMAN_SESSION",
        "DOCUMENT_UPLOAD_TIMEOUT",
        "DOCUMENT_ARCHIVED",
        "DOCUMENT_NOT_ARCHIVED",
        "DOCUMENT_REVISION_LIMIT_REACHED",
        "REVISION_NOT_LATEST",
        "REVISION_ALREADY_DECIDED",
        "REVISION_ALREADY_LATEST",
        "SELF_APPROVAL_FORBIDDEN",
        "REVISION_SEQUENCE_CONFLICT",
        "EXPORT_EMPTY",
        "DOCUMENT_TOO_LARGE",
        "REQUEST_TOO_LARGE",
        "DOCUMENT_REENCODE_TOO_LARGE",
        "EXPORT_TOO_LARGE",
        "DOCUMENT_TYPE_UNSUPPORTED",
        "DOCUMENT_REJECTED",
        "MULTIPART_INVALID",
    ):
        assert code in published, code
    # The generic refusals deliberately stay out of it.
    assert "HTTP_ERROR" not in published and "INTERNAL_ERROR" not in published


def test_row12_the_declared_error_statuses_gained_403_408_413_and_415():
    from backend.app.platform.delivery.routes import DELIVERY_ERROR_RESPONSES

    assert set(DELIVERY_ERROR_RESPONSES) == {400, 403, 408, 409, 412, 413, 415, 422, 428, 503}


def test_row12_the_meta_limits_key_set_is_pinned(env):
    """`Envelope.meta` is an unrestricted `dict[str, Any]` that generates as
    `[key: string]: unknown`, so these keys get no generated typing — this test is the
    only thing standing between a renamed key and a silently broken client."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="metalimits")
    pid = project["id"]
    created, _ = create_document(client, settings, pid, key="ml-doc")

    for path in (
        f"{PREFIX}/{pid}/documents",
        f"{PREFIX}/{pid}/documents/{created['document']['id']}",
    ):
        body = envelope(client.get(path, headers=headers(settings, "admin")), 200)
        assert set(body["meta"]) == EXPECTED_META_KEYS, path
        published = body["meta"]["limits"]
        assert set(published) == set(storage.DECLARED_MEDIA_TYPES), path
        for media_type, entry in published.items():
            assert entry["max_bytes"] == storage.MAX_INPUT_BYTES[media_type]
            assert set(entry) == (
                {"max_bytes", "max_pixels"} if media_type.startswith("image/") else {"max_bytes"}
            )
        assert body["meta"]["request_max_bytes"] == limits.REQUEST_MAX_BYTES == 21_037_056
        assert body["meta"]["max_revisions_per_document"] == 500
        assert body["meta"]["max_title_length"] == 200
        assert body["meta"]["max_note_bytes"] == 2000


def test_row12_writes_carry_an_empty_meta(env):
    """A write body *is* its stored receipt, so threading limits through the runner
    would freeze a replay's limits at write time for no gain (§5.0)."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="writemeta")
    pid = project["id"]
    _data, response = create_document(client, settings, pid, key="wm-doc")
    assert response.json()["meta"] == {}


# --------------------------------------------------------------------------- #
# Row 12 — the `_data_version` hook, in both directions
# --------------------------------------------------------------------------- #


def test_row12_data_version_still_resolves_a_project_body_with_no_version_key():
    """Every existing caller passes no `version_key`; their behaviour is byte-identical."""
    assert concurrency._data_version({"version": 4}) == 4
    assert concurrency._data_version({"project": {"version": 7}}) == 7
    assert concurrency._data_version({"baseline": {"id": 1}, "project": {"version": 9}}) == 9
    assert concurrency._data_version({"document": {"version": 3}}) is None


def test_row12_data_version_resolves_a_document_body_only_with_the_hook():
    assert concurrency._data_version({"document": {"version": 3}}, "document") == 3
    assert (
        concurrency._data_version({"document": {"version": 3}, "revision": {"id": 8}}, "document")
        == 3
    )
    # The hook never masks the default behaviour: a keyed lookup that finds nothing falls
    # through to the top-level/`project` rules rather than answering `None`.
    assert concurrency._data_version({"version": 5}, "document") == 5
    assert concurrency._data_version({"project": {"version": 6}}, "document") == 6
    assert concurrency._data_version({"revision": {"id": 8}}, "document") is None


def test_row12_the_document_writes_pass_the_hook():
    """Structural: **every** `run_write` and `authorized_replay` call in the documents
    router names the hook, or that response silently carries no `ETag` at all.

    Derived from the module's own syntax tree rather than from a string count, so a new
    write — or a new replay exit — fails here instead of shipping without a validator.
    The replay path matters as much as the original: a replayed upload that answered with
    no `ETag` would leave the client holding a response it cannot condition its next
    write on.
    """
    import ast

    tree = ast.parse(Path(documents_routes.__file__).read_text())
    missing = []
    seen = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in ("run_write", "authorized_replay"):
            continue
        seen += 1
        keywords = {keyword.arg for keyword in node.keywords}
        if "version_key" not in keywords:
            missing.append((node.func.id, node.lineno))
    assert seen >= 5, f"only {seen} runner calls were found"
    assert missing == [], missing


# --------------------------------------------------------------------------- #
# Row 16 — the UNIQUE handoff
# --------------------------------------------------------------------------- #


def test_row16_the_unique_gate_is_green_with_its_structural_set_unchanged():
    """W6 adds no UNIQUE a write cannot collide on: with no current-revision pointer
    there is no containment UNIQUE, and the contents table keys on a **primary key**,
    which that gate does not collect."""
    from backend.app import models

    declared = {
        constraint.name
        for table in models.Base.metadata.tables.values()
        if table.name.startswith("delivery_")
        for constraint in table.constraints
        if type(constraint).__name__ == "UniqueConstraint"
    }
    structural = {"uq_delivery_milestone_id_project"}
    unmapped = sorted(declared - structural - set(concurrency.MAPPED_UNIQUE_CONSTRAINTS))
    assert unmapped == [], unmapped
    for name in (
        "uq_delivery_document_revision_number",
        "uq_delivery_document_approval_revision",
    ):
        assert name in declared and name in concurrency.MAPPED_UNIQUE_CONSTRAINTS, name
    # The contents table's one-to-one is a PK, so it adds no UNIQUE at all.
    contents = models.DeliveryDocumentRevisionContent.__table__
    assert not [c for c in contents.constraints if type(c).__name__ == "UniqueConstraint"]


@pytest.mark.parametrize(
    ("wording", "code"),
    [
        ("uq_delivery_document_revision_number", "REVISION_SEQUENCE_CONFLICT"),
        (
            "delivery_document_revisions.document_id, delivery_document_revisions.revision_no",
            "REVISION_SEQUENCE_CONFLICT",
        ),
        ("uq_delivery_document_approval_revision", "REVISION_ALREADY_DECIDED"),
        ("delivery_document_approvals.revision_id", "REVISION_ALREADY_DECIDED"),
    ],
)
def test_row16_both_engines_wordings_map_to_the_same_code(wording, code):
    """PostgreSQL names the constraint; SQLite names the columns. Matching only one of
    them would mean the mapping silently does nothing on the other engine."""
    from sqlalchemy.exc import IntegrityError

    error = IntegrityError("stmt", {}, Exception(f"UNIQUE constraint failed: {wording}"))
    mapped = concurrency._integrity_error_to_delivery(error)
    assert mapped is not None, wording
    assert (mapped.status_code, mapped.code) == (409, code)


def test_row16_a_losing_revision_insert_is_the_sequence_conflict(env, monkeypatch):
    """Both writers pass the same `MAX(revision_no)`; the loser must land on the mapped
    409 rather than a 500. Driven by blinding the read the lock normally makes correct."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="seqconflict")
    pid = project["id"]
    created, _ = create_document(client, settings, pid, key="sc-doc")
    document_id = created["document"]["id"]

    # Stand exactly where the race lands: a second writer that still sees `MAX = 0`.
    monkeypatch.setattr(documents_routes, "_latest_revision_no", lambda db, document_id: 0)
    upload_revision(
        client,
        settings,
        pid,
        document_id,
        created["document"]["version"],
        key="sc-rev",
        status_code=409,
        code="REVISION_SEQUENCE_CONFLICT",
    )


def test_row16_a_losing_decision_insert_is_already_decided(env, monkeypatch):
    """The service layer pre-checks it, so reaching the constraint means two deciders
    passed the same pre-check — and the loser is still the matching 409."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="decconflict")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="dc1")
    created, _ = create_document(client, settings, pid, key="dc-doc")
    document = created["document"]
    csrf = cookie_login(client, "admin")
    first, _ = decide(
        client,
        settings,
        pid,
        document["id"],
        created["revision"]["id"],
        document["version"],
        csrf=csrf,
        key="dc-first",
    )

    real_scalar = type(db).scalar

    def blind(self, statement, *args, **kwargs):
        text = str(statement)
        if "delivery_document_approvals" in text and "revision_id" in text and "SELECT" in text:
            return None
        return real_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(type(db), "scalar", blind)
    decide(
        client,
        settings,
        pid,
        document["id"],
        created["revision"]["id"],
        first["document"]["version"],
        csrf=csrf,
        key="dc-second",
        status_code=409,
        code="REVISION_ALREADY_DECIDED",
    )
