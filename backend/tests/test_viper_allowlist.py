"""Viper credentials never grant dashboard, administration, or control access."""

import re

import httpx
import pytest
from fastapi import Depends
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from backend.app.auth import _allowlisted_viper_token, require_edit_or_viper, require_viper
from backend.tests.conftest import (
    ENDPOINTS,
    IMPORT_PATH,
    VIPER_TOKEN,
    WRONG_TOKEN,
    assert_envelope,
    cookie_login,
    user_headers,
)

PUBLIC_PATHS = {"/api/v1/auth/login", "/api/v1/platform/auth/login"}



@pytest.mark.parametrize("method,path", [
    ("GET", "/api/v1/dashboard/overview"),
    ("GET", "/api/v1/attendance/today"),
    ("GET", "/api/v1/reports/daily"),
    ("GET", "/api/v1/goals"),
    ("GET", "/api/v1/project-conditions"),
    ("POST", "/api/v1/projects"),
    ("GET", "/api/v1/users"),
    ("POST", "/api/v1/google-sheet/import"),
    ("POST", "/api/v1/sheets/sync/attendance"),
    ("POST", "/api/v1/assistant/abort"),
    ("GET", "/api/v1/hq/overview"),
])
@pytest.mark.parametrize("auth", ["valid", "missing", "wrong", "bearer"])
def test_viper_cannot_authenticate_other_routes(viper_client, method, path, auth):
    client, _ = viper_client
    headers = {
        "valid": {"X-Viper-Token": VIPER_TOKEN},
        "missing": {},
        "wrong": {"X-Viper-Token": WRONG_TOKEN},
        "bearer": {"Authorization": f"Bearer {VIPER_TOKEN}"},
    }[auth]
    response = client.request(method, path, headers=headers)
    message = "Invalid token" if auth == "bearer" else "Missing bearer token"
    assert_envelope(response, 401, message=message)


@pytest.mark.parametrize("dependency", [require_viper, require_edit_or_viper])
@pytest.mark.parametrize("path", [
    "/api/v1/not-allowed",
    "/api/v1/viper",
    "/api/v1/viper-extra/report",
    "/api/v1/attendance/import-sheet-extra",
    "/api/v1/attendance/import-sheet/extra",
    "/api/v2/viper/report",
    "/viper/report",
    "/attendance/import-sheet",
])
@pytest.mark.parametrize("transport", ["header", "bearer"])
def test_viper_dependencies_fail_closed_outside_allowlist(
    viper_client, dependency, path, transport,
):
    client, _ = viper_client

    def protected_probe():
        return {"data": {"access": "granted"}, "meta": {}, "error": None}

    # An isolated test-only route catches accidental reuse of either dependency.
    client.app.add_api_route(
        path, protected_probe, methods=["POST"], dependencies=[Depends(dependency)],
    )
    headers = (
        {"X-Viper-Token": VIPER_TOKEN} if transport == "header"
        else {"Authorization": f"Bearer {VIPER_TOKEN}"}
    )
    response = client.post(path, headers=headers)
    assert_envelope(response, 401, message="Invalid Viper token")

# --------------------------------------------------------------------------- #
# Review follow-ups (Claude review of the allowlist): root_path, user branches
# off the allowlist, route-table walk, positive control.
# --------------------------------------------------------------------------- #

ROOT = "/sigma"


def _probe(client, path, dependency):
    def protected_probe():
        return {"data": {"access": "granted"}, "meta": {}, "error": None}

    client.app.add_api_route(path, protected_probe, methods=["POST"], dependencies=[Depends(dependency)])


def test_allowlist_survives_a_root_path_prefix(viper_client):
    """Finding 1: behind `--root-path`/SCRIPT_NAME the raw ASGI path carries the prefix."""
    client, _ = viper_client
    proxied = TestClient(client.app, root_path=ROOT)
    for path in ENDPOINTS:
        r = proxied.post(ROOT + path, headers={"X-Viper-Token": VIPER_TOKEN}, json=ENDPOINTS[path])
        assert_envelope(r, 200)
    r = proxied.get(ROOT + "/api/v1/auth/me", headers={"X-Viper-Token": VIPER_TOKEN})
    assert_envelope(r, 401, message="Missing bearer token")


def test_probe_route_under_viper_prefix_is_allowed_positive_control(viper_client):
    """Finding 11: the allowlist is a filter, not a blanket deny."""
    client, _ = viper_client
    _probe(client, "/api/v1/viper/probe", require_viper)
    r = client.post("/api/v1/viper/probe", headers={"X-Viper-Token": VIPER_TOKEN})
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"access": "granted"}


def test_probe_route_under_viper_prefix_with_root_path_is_allowed(viper_client):
    client, _ = viper_client
    _probe(client, "/api/v1/viper/probe", require_edit_or_viper)
    proxied = TestClient(client.app, root_path=ROOT)
    r = proxied.post(ROOT + "/api/v1/viper/probe", headers={"X-Viper-Token": VIPER_TOKEN})
    assert r.status_code == 200, r.text


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def test_valid_viper_token_refused_on_every_route_outside_allowlist(viper_client):
    """Finding 4: walk the route table instead of a hand-maintained deny list."""
    client, _ = viper_client
    checked = []
    for route in client.app.routes:
        if not isinstance(route, APIRoute) or route.path in ENDPOINTS:
            continue
        for method in sorted(route.methods - {"HEAD"}):
            r = client.request(method, _concrete(route.path), headers={"X-Viper-Token": VIPER_TOKEN})
            checked.append((method, route.path))
            assert r.status_code >= 400, (method, route.path, r.status_code, r.text)
            if route.path not in PUBLIC_PATHS:
                assert_envelope(r, 401, message="Missing bearer token")
    assert len(checked) >= 30, checked


def test_viper_dependencies_attached_only_to_allowlisted_routes(viper_client):
    """Finding 4 (structural): no route outside the allowlist carries a Viper dependency."""
    client, _ = viper_client
    viper_deps = {require_viper, require_edit_or_viper, _allowlisted_viper_token}

    def calls(dependant):
        yield dependant.call
        for sub in dependant.dependencies:
            yield from calls(sub)

    guarded = {
        route.path
        for route in client.app.routes
        if isinstance(route, APIRoute) and viper_deps & set(calls(route.dependant))
    }
    assert guarded == set(ENDPOINTS)


OFF_ALLOWLIST_PROBE = "/api/v1/probe-edit-or-viper"


def test_edit_or_viper_off_allowlist_still_accepts_edit_jwt(viper_client):
    """Finding 2: off the allowlist only a presented Viper credential is refused."""
    client, settings = viper_client
    _probe(client, OFF_ALLOWLIST_PROBE, require_edit_or_viper)
    for role in ("admin", "manager"):
        r = client.post(OFF_ALLOWLIST_PROBE, headers=user_headers(settings, role))
        assert r.status_code == 200, (role, r.text)
    r = client.post(OFF_ALLOWLIST_PROBE, headers=user_headers(settings, "viewer"))
    assert_envelope(r, 403, message="This account is read-only")
    r = client.post(OFF_ALLOWLIST_PROBE)
    assert_envelope(r, 401, message="Missing bearer token")


def test_edit_or_viper_off_allowlist_still_accepts_cookie_session(viper_client):
    client, _ = viper_client
    _probe(client, OFF_ALLOWLIST_PROBE, require_edit_or_viper)
    csrf = cookie_login(client, "admin")
    r = client.post(OFF_ALLOWLIST_PROBE)
    assert_envelope(r, 403, message="CSRF token missing or invalid")
    r = client.post(OFF_ALLOWLIST_PROBE, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text


async def _raw_authorization_call(client, path, raw_auth, cookies):
    transport = httpx.ASGITransport(app=client.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", cookies=cookies) as ac:
        return await ac.post(path, headers=[(b"authorization", raw_auth.encode("latin-1"))])


def test_viper_bearer_with_unusable_authorization_does_not_reach_cookie(viper_client):
    """An unusable Authorization header is not a Viper bearer and never falls back to the cookie."""
    import asyncio

    client, _ = viper_client
    cookie_login(client, "admin")
    raw = client.cookies.get("sigma_session")
    for header in ("", "Basic x"):
        r = asyncio.run(_raw_authorization_call(client, IMPORT_PATH, header, {"sigma_session": raw}))
        assert r.status_code == 401, (header, r.status_code, r.text)


def test_edit_or_viper_off_allowlist_refuses_presented_viper_credentials(viper_client):
    client, settings = viper_client
    _probe(client, OFF_ALLOWLIST_PROBE, require_edit_or_viper)
    for headers in (
        {"X-Viper-Token": VIPER_TOKEN},
        {"Authorization": f"Bearer {VIPER_TOKEN}"},
        {"X-Viper-Token": VIPER_TOKEN, **user_headers(settings, "admin")},
    ):
        r = client.post(OFF_ALLOWLIST_PROBE, headers=headers)
        assert_envelope(r, 401, message="Invalid Viper token")


# --------------------------------------------------------------------------- #
# A *blank* X-Viper-Token is a presented credential, not an absent one.
# FastAPI's APIKeyHeader(auto_error=False) collapses "" to None, which would let a
# blank header fall through to the bearer token or the cookie session.
# --------------------------------------------------------------------------- #

BLANK = ["", "   "]


@pytest.mark.parametrize("blank", BLANK)
def test_blank_viper_header_never_falls_through_to_bearer(viper_client, blank):
    """A blank Viper header plus a valid user JWT is 401 — on and off the allowlist."""
    client, settings = viper_client
    _probe(client, OFF_ALLOWLIST_PROBE, require_edit_or_viper)
    for path in (IMPORT_PATH, OFF_ALLOWLIST_PROBE):
        r = client.post(path, headers={"X-Viper-Token": blank, **user_headers(settings, "admin")})
        assert_envelope(r, 401, message="Invalid Viper token")


@pytest.mark.parametrize("blank", BLANK)
def test_blank_viper_header_never_falls_through_to_cookie(viper_client, blank):
    """…and never to the cookie session either, CSRF token or not."""
    client, _ = viper_client
    csrf = cookie_login(client, "admin")
    for headers in ({}, {"X-CSRF-Token": csrf}):
        r = client.post(IMPORT_PATH, headers={"X-Viper-Token": blank, **headers})
        assert_envelope(r, 401, message="Invalid Viper token")


@pytest.mark.parametrize("blank", BLANK)
def test_blank_viper_header_rejected_on_viper_routes(viper_client, blank):
    """require_viper refuses a blank header on /api/v1/viper/*, bearer or not."""
    client, settings = viper_client
    for path, payload in ENDPOINTS.items():
        if path == IMPORT_PATH:
            continue
        for extra in (
            {},
            {"Authorization": f"Bearer {VIPER_TOKEN}"},
            user_headers(settings, "admin"),
        ):
            r = client.post(path, headers={"X-Viper-Token": blank, **extra}, json=payload)
            assert_envelope(r, 401, message="Invalid Viper token")


@pytest.mark.parametrize("blank", BLANK)
def test_blank_viper_header_rejected_with_viper_bearer_on_import(viper_client, blank):
    """The blank header decides even when the bearer carries the real Viper secret."""
    client, _ = viper_client
    r = client.post(
        IMPORT_PATH,
        headers={"X-Viper-Token": blank, "Authorization": f"Bearer {VIPER_TOKEN}"},
    )
    assert_envelope(r, 401, message="Invalid Viper token")
