"""Viper credentials never grant dashboard, administration, or control access."""

import pytest
from fastapi import Depends

from backend.app.auth import require_edit_or_viper, require_viper

from backend.tests.test_viper_contract import (
    VIPER_TOKEN,
    WRONG_TOKEN,
    assert_envelope,
    viper_client,
)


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
