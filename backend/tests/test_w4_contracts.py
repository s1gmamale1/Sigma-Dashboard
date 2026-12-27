"""`contracts/` is the contract of record — this keeps it honest (§7).

Split deliberately: pytest checks the **OpenAPI snapshot**, which is the half a Python
change can break and the half that is fast (no node, no npx, no network).
`contracts/check_drift.sh` checks *everything*, including the generated TypeScript, and
is run by the author and by Raphael. A machine without node still gets the snapshot
verified here.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
SNAPSHOT = CONTRACTS / "openapi.json"
PLATFORM_PREFIX = "/api/v1/platform"

sys.path.insert(0, str(CONTRACTS.parent))
from contracts._snapshot import openapi_document, render  # noqa: E402


@pytest.fixture(scope="module")
def snapshot() -> dict:
    assert SNAPSHOT.exists(), "contracts/openapi.json is the contract of record and must be checked in"
    return json.loads(SNAPSHOT.read_text())


def test_the_snapshot_matches_the_app(snapshot):
    """The one assertion that makes `contracts/` real rather than decorative."""
    assert render(openapi_document()) == SNAPSHOT.read_text(), (
        "contracts/openapi.json has drifted from the code — run ./contracts/generate.sh"
    )


def test_the_snapshot_is_rendered_deterministically():
    """Sorted keys, 2-space indent, trailing newline: a reviewable, stable diff."""
    text = SNAPSHOT.read_text()
    assert text.endswith("}\n")
    assert render(json.loads(text)) == text
    # Generating twice in one process must produce the identical bytes.
    assert render(openapi_document()) == render(openapi_document())


def test_the_snapshot_carries_no_machine_specific_path():
    text = SNAPSHOT.read_text()
    for fragment in ("/home/", "/workspace/", "/Users/"):
        assert fragment not in text, f"{fragment} leaked into the contract snapshot"


def test_every_delivery_route_is_in_the_snapshot(snapshot):
    from backend.app.main import create_app

    app = create_app()
    live = {
        route.path
        for route in app.routes
        if getattr(route, "path", "").startswith(PLATFORM_PREFIX)
    }
    assert live, "no platform routes found — the prefix changed?"
    documented = {path for path in snapshot["paths"] if path.startswith(PLATFORM_PREFIX)}
    assert live == documented, {
        "undocumented": sorted(live - documented),
        "stale": sorted(documented - live),
    }


def test_no_delivery_write_has_an_empty_success_schema(snapshot):
    """Snapshot equality alone proves nothing about *write* responses if every write
    documents `{}`. Each one must publish the envelope it actually returns."""
    empty = []
    for path, operations in snapshot["paths"].items():
        if "/platform/projects" not in path:
            continue
        for method, operation in operations.items():
            if method.upper() not in ("POST", "PATCH", "DELETE"):
                continue
            for code, response in operation.get("responses", {}).items():
                if not code.startswith("2"):
                    continue
                schema = response.get("content", {}).get("application/json", {}).get("schema")
                if not schema:
                    empty.append((method.upper(), path, code))
    assert empty == [], empty


def test_the_generated_client_carries_the_csrf_header():
    """Cookie-authenticated writes are 403 without it (`backend/app/auth.py`)."""
    client = (CONTRACTS / "typescript" / "client.ts").read_text()
    assert "X-CSRF-Token" in client and "UNSAFE_METHODS" in client


def test_the_internal_write_lock_is_not_in_the_published_contract():
    """`write_seq` is a lock, not a concurrency token (§2.1): never in a response,
    never accepted in a request, never in OpenAPI."""
    assert "write_seq" not in SNAPSHOT.read_text()


def test_the_delivery_error_codes_are_a_frozen_union_in_the_snapshot(snapshot):
    """A client branches on `error.code`, so the union has to be *in the contract* —
    checking the hand-written client's text proved only that somebody retyped it."""
    from typing import get_args

    from backend.app.schemas import DeliveryErrorCode

    codes = set(get_args(DeliveryErrorCode))
    assert "SELF_ACCEPTANCE_FORBIDDEN" in codes and "WRITE_CONFLICT_RETRY" in codes
    published = snapshot["components"]["schemas"]["DeliveryErrorBody"]["properties"]["code"]
    assert set(published["enum"]) == codes, {
        "missing_from_snapshot": sorted(codes - set(published["enum"])),
        "stale_in_snapshot": sorted(set(published["enum"]) - codes),
    }


def test_the_delivery_error_envelope_is_referenced_by_the_delivery_routes(snapshot):
    """Declaring the schema is pointless if no operation points at it."""
    referencing = [
        (method.upper(), path, code)
        for path, operations in snapshot["paths"].items()
        if "/platform/projects" in path
        for method, operation in operations.items()
        for code, response in operation.get("responses", {}).items()
        if "DeliveryErrorEnvelope"
        in str(response.get("content", {}).get("application/json", {}).get("schema", ""))
    ]
    assert referencing, "no delivery operation documents DeliveryErrorEnvelope"
    # Every write documents the coded refusals it can actually emit.
    writes = {
        (method.upper(), path)
        for path, operations in snapshot["paths"].items()
        if "/platform/projects" in path
        for method in operations
        # `PUT` joined the family with the W5 icon upload; it is a write like any other.
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE")
    }
    documented = {(method, path) for method, path, _ in referencing}
    assert writes == documented, sorted(writes - documented)


def test_the_client_derives_its_error_code_type_from_the_generated_types():
    """Not a retyped copy: a second source of truth drifts the moment a code is added."""
    client = (CONTRACTS / "typescript" / "client.ts").read_text()
    assert 'components["schemas"]["DeliveryErrorBody"]["code"]' in client
    assert 'import type { components, paths } from "./api";' in client
    types = (CONTRACTS / "typescript" / "api.d.ts").read_text()
    assert "DeliveryErrorBody" in types
    assert "SELF_ACCEPTANCE_FORBIDDEN" in types


def test_the_generated_typescript_is_checked_in_and_matches_the_snapshot():
    """Not regenerated here (that needs npx); checked for presence and for being built
    from *this* snapshot rather than an older one."""
    types = CONTRACTS / "typescript" / "api.d.ts"
    assert types.exists(), "contracts/typescript/api.d.ts must be checked in"
    text = types.read_text()
    assert "auto-generated by openapi-typescript" in text
    assert "write_seq" not in text
    # A few delivery paths, as a cheap staleness probe on the generated types.
    for path in (
        f"{PLATFORM_PREFIX}/projects",
        PLATFORM_PREFIX + "/projects/{project_id}/tasks/{task_id}/accept",
        PLATFORM_PREFIX + "/projects/{project_id}/progress",
    ):
        assert path in text, f"{path} is missing from the generated types — regenerate"


def test_both_scripts_pin_the_same_exact_generator_version():
    """A floating version would make the drift check report releases as drift."""
    generate = (CONTRACTS / "generate.sh").read_text()
    check = (CONTRACTS / "check_drift.sh").read_text()
    pinned = [
        line.strip() for line in generate.splitlines() if line.strip().startswith("GENERATOR=")
    ]
    assert len(pinned) == 1, pinned
    assert pinned[0] in check.replace("\n", "\n"), "the two scripts pin different versions"
    version = pinned[0].split("@")[-1].strip('"')
    assert version[0].isdigit(), f"generator version must be exact, got {version!r}"
    assert "^" not in pinned[0] and "latest" not in pinned[0]


def test_check_drift_exits_nonzero_on_a_mutated_snapshot(tmp_path):
    """The gate has to actually fail. Proven against a copy, never the real tree."""
    import shutil

    # Only the *artifacts* are copied, and the real script is pointed at the copy: the
    # repo's own checked-in files are never mutated by this test.
    sandbox = tmp_path / "artifacts"
    (sandbox / "typescript").mkdir(parents=True)
    shutil.copy(CONTRACTS / "typescript" / "api.d.ts", sandbox / "typescript" / "api.d.ts")
    mutated = json.loads(SNAPSHOT.read_text())
    mutated["paths"]["/api/v1/platform/projects/__invented__"] = {"get": {"responses": {}}}
    (sandbox / "openapi.json").write_text(render(mutated))

    result = subprocess.run(
        [str(CONTRACTS / "check_drift.sh"), str(sandbox)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "DRIFT" in result.stdout or "DRIFT" in result.stderr


def test_the_scripts_are_executable():
    for name in ("generate.sh", "check_drift.sh"):
        assert (CONTRACTS / name).stat().st_mode & 0o100, f"{name} must be executable"
