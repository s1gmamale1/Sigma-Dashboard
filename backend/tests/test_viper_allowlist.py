"""Viper credentials never grant dashboard, administration, or control access."""

import pytest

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
