"""W5 phase-1 QA carry-forward: every platform datetime carries an explicit UTC offset.

The defect: `DateTime(timezone=True)` columns hold UTC on both engines, but only
PostgreSQL hands the value back with a `tzinfo`. On SQLite the driver returns naive
datetimes, so the identical row serialized as `...T09:00:00` instead of `...T09:00:00Z`
and the UI read it as **local time** — a shown time and date that can be hours wrong
(W5 QA gate, Mikey + Leo; `web/src/components/w3/primitives.tsx:224`).

This suite is the gate, not a sample: it **walks** the platform reads and writes and
fails on any offset-less datetime anywhere in the response — at any depth, in any list,
in any handwritten `dict[str, Any]` payload. Adding a route or a field cannot quietly
reintroduce the bug as long as the route is exercised here, and `test_every_delivery_get_route_is_walked`
asserts that the walk really does cover the delivery `GET` surface.

Plain **dates** are deliberately left alone: `due_date`, `shift_date` and
`period_start` carry no time of day, so there is no instant for an offset to qualify.
Legacy `/api/v1` responses and the Viper contract are out of scope by design and are
asserted *unchanged* below.

Runs on SQLite and PostgreSQL 17 through the existing `db_engine` fixture. Synthetic
data only.
"""

from __future__ import annotations

import re
from datetime import datetime

import pytest
from sqlalchemy import select
from starlette.routing import Match

from backend.app.models import Person, User
from backend.app.platform.delivery import routes as delivery_routes
from backend.app.platform.delivery import tasks as delivery_tasks
from backend.app.platform.documents import routes as delivery_documents
from backend.app.schemas import ensure_utc, utc_aware
from backend.tests.conftest import cookie_login, user_headers
from backend.tests.test_w5_icon_routes import ICON_PNG, icon_path
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    headers,
    make_project,
    make_task,
    advance_to_in_review,
    user_id,
)

PLATFORM = "/api/v1/platform"

#: An ISO-8601 value that carries a time of day. `date` values (`YYYY-MM-DD`) do not
#: match, which is the point — they are exempt.
_DATETIME_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
#: ...and the offset that one must end with: `Z`, `+HH:MM` or `-HH:MM`.
_HAS_OFFSET = re.compile(r"(Z|[+-]\d{2}:?\d{2})$")


def offsetless(payload, path: str = "$") -> list[str]:
    """Every JSON path under `payload` holding a datetime with no UTC offset.

    Walks dicts and lists rather than checking a list of known field names: a *list*
    fails open, which is exactly how two required fields slipped past the W5 contract
    gate. Anything that is not a datetime-looking string is not this check's business.
    """
    found: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            found += offsetless(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            found += offsetless(value, f"{path}[{index}]")
    elif isinstance(payload, str) and _DATETIME_TEXT.match(payload):
        if not _HAS_OFFSET.search(payload):
            found.append(f"{path} = {payload!r}")
    return found


def assert_offsets(response, label: str):
    """The assertion every walked response goes through."""
    assert response.status_code < 300, f"{label}: {response.status_code} {response.text}"
    breaches = offsetless(response.json())
    assert not breaches, f"{label} returned offset-less datetimes: {breaches}"
    return response.json()


# --------------------------------------------------------------------------- #
# The fixture under test: one project with every child object populated.
# --------------------------------------------------------------------------- #


@pytest.fixture
def populated(env):
    """A project carrying every row type a platform read can surface a timestamp from."""
    client, db, settings = env
    db.add(Person(slug="ts-person", display_name="Timestamp Person"))
    db.commit()
    project = make_project(client, settings, slug="stamps")
    pid = project["id"]
    viewer = user_id(db, "viewer")
    add_member(client, settings, pid, viewer, kind="member")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones",
            json={"title": "M1", "due_date": "2027-01-31"},
            headers=headers(settings, "admin", key="ts-m1"),
        ),
        201,
    )
    task = make_task(client, settings, pid, assignee=viewer, milestone_id=milestone["id"])
    advance_to_in_review(client, settings, pid, task)
    data_of(
        client.post(
            f"{PREFIX}/{pid}/repo-link",
            json={"provider": "github", "provider_repo_id": "R_ts"},
            headers=headers(settings, "admin", key="ts-repo"),
        ),
        201,
    )
    data_of(
        client.put(
            icon_path(pid),
            content=ICON_PNG,
            headers={
                **headers(settings, "admin", key="ts-icon", if_match=project["version"]),
                "Content-Type": "image/png",
            },
        ),
        200,
    )
    document = data_of(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=_document_body(),
            headers={
                **headers(settings, "admin", key="ts-doc"),
                "Content-Type": f"multipart/form-data; boundary={_DOC_BOUNDARY}",
            },
        ),
        201,
    )
    return client, db, settings, pid, milestone, task, document["document"], document["revision"]


#: One synthetic text document, assembled inline: `python-multipart` is not installed, so
#: there is nothing in the dependency set that could build this body.
_DOC_BOUNDARY = "ts-doc-boundary"


def _document_body() -> bytes:
    return (
        f"--{_DOC_BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="title"\r\n\r\n'
        "Timestamps\r\n"
        f"--{_DOC_BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="file"; filename="stamps.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "synthetic\r\n"
        f"--{_DOC_BOUNDARY}--\r\n"
    ).encode()


def document_binary_paths(project_id: int, document: dict, revision: dict) -> list[str]:
    """The document GETs that serve bytes rather than an envelope (W6 §5.7, §8)."""
    base = f"{PREFIX}/{project_id}/documents"
    return [
        f"{base}/export",
        f"{base}/{document['id']}/export",
        f"{base}/{document['id']}/revisions/{revision['id']}/content",
    ]


def platform_get_paths(
    project_id: int,
    milestone_id: int,
    task_id: int,
    document: dict | None = None,
    revision: dict | None = None,
) -> list[str]:
    person_free = [
        f"{PLATFORM}/home",
        f"{PLATFORM}/performance",
        f"{PLATFORM}/people",
        f"{PLATFORM}/administration/overview",
        f"{PLATFORM}/administration/users",
        f"{PLATFORM}/auth/session",
        f"{PLATFORM}/reviews",
        PREFIX,
        f"{PREFIX}/{project_id}",
        f"{PREFIX}/{project_id}/members",
        f"{PREFIX}/{project_id}/member-candidates",
        f"{PREFIX}/{project_id}/milestones",
        f"{PREFIX}/{project_id}/tasks",
        f"{PREFIX}/{project_id}/tasks/{task_id}",
        f"{PREFIX}/{project_id}/progress",
        f"{PREFIX}/{project_id}/activity",
    ]
    if document is not None and revision is not None:
        base = f"{PREFIX}/{project_id}/documents"
        person_free += [
            base,
            f"{base}/{document['id']}",
            f"{base}/{document['id']}/revisions",
            f"{base}/{document['id']}/revisions/{revision['id']}",
        ]
    return person_free



def _matched_template(routes, path: str) -> str | None:
    """The declared template a concrete path resolves to, via Starlette's own matcher."""
    scope = {
        "type": "http",
        "method": "GET",
        "path": path.split("?")[0],
        "path_params": {},
        "headers": [],
        "query_string": b"",
    }
    for route in routes:
        match, _ = route.matches(scope)
        if match is Match.FULL:
            return route.path
    return None


# --------------------------------------------------------------------------- #
# 1. The walk.
# --------------------------------------------------------------------------- #


def test_every_platform_read_carries_utc_offsets(populated):
    """The gate. On SQLite this fails on the pre-fix code for `created_at`/`updated_at`
    on every one of these routes."""
    client, db, settings, pid, milestone, task, document, revision = populated
    person = db.scalar(select(Person.id).where(Person.slug == "ts-person"))
    admin = user_id(db, "admin")
    paths = platform_get_paths(pid, milestone["id"], task["id"], document, revision) + [
        f"{PLATFORM}/performance?person_id={person}",
        f"{PLATFORM}/people/{person}",
        f"{PLATFORM}/administration/users/{admin}",
        f"{PREFIX}/{pid}/tasks?milestone_id={milestone['id']}",
        f"{PLATFORM}/reviews?project_id={pid}",
    ]
    walked = 0
    for path in paths:
        assert_offsets(client.get(path, headers=headers(settings, "admin")), path)
        walked += 1
    assert walked == len(paths) and walked >= 20


def test_every_platform_write_response_carries_utc_offsets(env):
    """Writes return a pre-built body that FastAPI never re-validates — the stored
    idempotency receipt *is* that body — so they need their own pass."""
    client, db, settings = env
    viewer = user_id(db, "viewer")
    created = client.post(
        PREFIX,
        json={"slug": "written", "name": "Written"},
        headers=headers(settings, "admin", key="w-1"),
    )
    project = assert_offsets(created, "POST /projects")["data"]
    pid = project["id"]

    writes = [
        (
            "PATCH /projects",
            lambda: client.patch(
                f"{PREFIX}/{pid}",
                json={"name": "Renamed"},
                headers=headers(settings, "admin", if_match=project["version"]),
            ),
        ),
        (
            "POST /members",
            lambda: client.post(
                f"{PREFIX}/{pid}/members",
                json={"user_id": viewer, "kind": "member"},
                headers=headers(settings, "admin", key="w-2"),
            ),
        ),
        (
            "POST /milestones",
            lambda: client.post(
                f"{PREFIX}/{pid}/milestones",
                json={"title": "MW", "due_date": "2027-02-01"},
                headers=headers(settings, "admin", key="w-3"),
            ),
        ),
        (
            "POST /tasks",
            lambda: client.post(
                f"{PREFIX}/{pid}/tasks",
                json={"title": "TW", "weight": 2, "assignee_user_id": viewer},
                headers=headers(settings, "admin", key="w-4"),
            ),
        ),
        (
            "POST /repo-link",
            lambda: client.post(
                f"{PREFIX}/{pid}/repo-link",
                json={"provider": "github", "provider_repo_id": "R_w"},
                headers=headers(settings, "admin", key="w-5"),
            ),
        ),
    ]
    stamped = {}
    for label, call in writes:
        stamped[label] = assert_offsets(call(), label)["data"]

    task = stamped["POST /tasks"]
    moved = assert_offsets(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"status": "in_progress"},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        "PATCH /tasks",
    )["data"]
    submitted = assert_offsets(
        client.post(
            f"{PREFIX}/{pid}/tasks/{moved['id']}/submit",
            json={},
            headers=headers(settings, "viewer", if_match=moved["version"]),
        ),
        "POST /submit",
    )["data"]
    assert_offsets(
        client.post(
            f"{PREFIX}/{pid}/tasks/{submitted['id']}/accept",
            json={},
            headers=headers(settings, "admin", if_match=submitted["version"]),
        ),
        "POST /accept",
    )
    current = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    assert_offsets(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={},
            headers=headers(settings, "admin", key="w-6", if_match=current["version"]),
        ),
        "POST /scope/baseline",
    )
    icon = assert_offsets(
        client.put(
            icon_path(pid),
            content=ICON_PNG,
            headers={
                **headers(
                    settings,
                    "admin",
                    key="w-7",
                    if_match=data_of(
                        client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200
                    )["version"],
                ),
                "Content-Type": "image/png",
            },
        ),
        "PUT /icon",
    )["data"]
    assert icon["icon"]["updated_at"].endswith(("Z", "+00:00"))


def test_a_cookie_session_sees_the_same_offsets(populated):
    """The transport the SPA actually uses, in case a payload is ever built per path."""
    client, db, settings, pid, milestone, task, document, revision = populated
    csrf = cookie_login(client, "admin")
    for path in platform_get_paths(pid, milestone["id"], task["id"], document, revision):
        assert_offsets(client.get(path), f"cookie {path}")
    assert csrf


def test_a_replayed_write_receipt_carries_the_offsets_too(env):
    """The receipt is stored before the commit and returned byte-identically, so if the
    offset were added on the way out the replay would disagree with the original."""
    client, db, settings = env
    first = client.post(
        PREFIX, json={"slug": "receipted", "name": "Receipted"},
        headers=headers(settings, "admin", key="r-1"),
    )
    original = assert_offsets(first, "POST /projects")
    replay = client.post(
        PREFIX, json={"slug": "receipted", "name": "Receipted"},
        headers=headers(settings, "admin", key="r-1"),
    )
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json() == original


# --------------------------------------------------------------------------- #
# 2. The walk is not allowed to go stale.
# --------------------------------------------------------------------------- #


def test_every_delivery_get_route_is_walked(populated):
    """A new read route with a timestamp would otherwise pass this file by never being
    visited. Compares the walked paths against the routers' declared `GET` templates."""
    client, db, settings, pid, milestone, task, document, revision = populated
    declared = {
        route.path
        # W6 §2.1 item 6: this tuple is enumerated explicitly, so a new router is
        # silently skipped unless it is named here — which is why the documents router
        # had to be added in the same commit as its routes. `test_w6_authz.py` proves
        # the extension is not vacuous by removing one documents GET and watching the
        # comparison below fail.
        for module in (delivery_routes, delivery_tasks, delivery_documents)
        for route in module.router.routes
        if "GET" in getattr(route, "methods", set())
    }
    # Each walked path resolved back to its template by the **routers' own matcher**,
    # not by substituting ids into strings: in a fresh database the project and its first
    # task are both id 1, so a substitution map cannot tell `/projects/1` from
    # `/projects/1/tasks/1`'s task segment and silently mislabels one of them.
    routes = [
        route
        for module in (delivery_routes, delivery_tasks, delivery_documents)
        for route in module.router.routes
        if "GET" in getattr(route, "methods", set())
    ]
    walked = {
        _matched_template(routes, path)
        for path in platform_get_paths(pid, milestone["id"], task["id"], document, revision)
        # The two document binaries are walked for completeness only: a ZIP and an
        # attachment carry no JSON, so they are deliberately outside the offset walk.
        + document_binary_paths(pid, document, revision)
    }
    missing = declared - walked
    assert not missing, f"delivery GET routes never walked by this file: {sorted(missing)}"


# --------------------------------------------------------------------------- #
# 3. The exemptions, asserted rather than assumed.
# --------------------------------------------------------------------------- #


def test_plain_dates_are_left_alone(populated):
    """A `due_date` is a date, not an instant: no offset, and `ensure_utc` must not
    invent one. `datetime` subclasses `date`, so this is a real trap."""
    client, db, settings, pid, milestone, task, document, revision = populated
    items = data_of(
        client.get(f"{PREFIX}/{pid}/milestones", headers=headers(settings, "admin")), 200
    )["items"]
    assert items[0]["due_date"] == "2027-01-31"
    assert offsetless(items) == []


def test_legacy_api_v1_responses_are_unchanged(env):
    """Out of scope by instruction: the legacy surface keeps rendering what it rendered,
    so `StrictModel` is untouched and only `PlatformModel` carries the rule."""
    client, db, settings = env
    body = client.get("/api/v1/users", headers=user_headers(settings, "admin")).json()
    stamps = [row["created_at"] for row in body["data"]]
    assert stamps, "no legacy rows to compare"
    engine = db.get_bind().dialect.name
    if engine == "sqlite":
        assert all(not _HAS_OFFSET.search(stamp) for stamp in stamps), stamps
    else:
        assert all(_HAS_OFFSET.search(stamp) for stamp in stamps), stamps


def test_ensure_utc_is_exact_about_what_it_touches():
    """Unit cover for the helper the whole gate rests on."""
    naive = datetime(2026, 12, 28, 9, 0, 0)
    assert utc_aware(naive).isoformat() == "2026-12-28T09:00:00+00:00"
    already = utc_aware(naive)
    assert utc_aware(already) is already
    nested = ensure_utc({"a": [{"b": naive}], "c": ("x", naive), "d": naive.date(), "e": 1})
    assert nested["a"][0]["b"].tzinfo is not None
    assert nested["c"][1].tzinfo is not None
    assert nested["d"] == naive.date() and not hasattr(nested["d"], "tzinfo")
    assert nested["e"] == 1
