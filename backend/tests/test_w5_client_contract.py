"""The typed client's half of `contracts/` (W5 carry-forward).

Two things are gated here that `test_w4_contracts.py` cannot gate:

1. **The binary icon declarations.** `PUT /icon` now publishes a raw image request body,
   and it has to do so *without* giving FastAPI a body parameter — a parameter would make
   the framework read and buffer the upload before authorization, which is the whole
   ordering §7.4 exists to protect. The declaration therefore lives in `openapi_extra`,
   and the test asserts both halves: the document has the body, the route does not.

2. **The gate's exit codes.** `contracts/typecheck.sh` is the only check that can fail for
   two incompatible reasons — "node is missing, nothing was checked" and "the client no
   longer compiles" — and `tsc` reports its own diagnostics as exit **2**, the code the
   script used to reserve for a missing `npx`. A compile error was therefore reportable
   upstream as "install node". The injected-error test below is what stops that coming
   back; it runs against a *copy* of the artifacts and never mutates the repo tree.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "contracts"
SNAPSHOT = CONTRACTS / "openapi.json"
ICON_PATH = "/api/v1/platform/projects/{project_id}/icon"

#: `icons.ALLOWED_FORMATS` as media types. The *response* is PNG only, because the
#: pipeline re-encodes everything it accepts.
ACCEPTED_MEDIA_TYPES = {"image/png", "image/jpeg", "image/webp"}

#: The exit codes every `contracts/*.sh` script shares. Named here so a change to one of
#: them is a test change, not a silent reinterpretation by a caller.
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NO_TOOL = 2
EXIT_RUNTIME = 3


@pytest.fixture(scope="module")
def snapshot() -> dict:
    return json.loads(SNAPSHOT.read_text())


def _have(*tools: str) -> bool:
    return all(shutil.which(tool) is not None for tool in tools)


# --- 1. The binary declarations ----------------------------------------------------


def test_put_icon_declares_the_raw_image_request_body(snapshot):
    """Without this the generated client has no way to know the route takes bytes."""
    body = snapshot["paths"][ICON_PATH]["put"]["requestBody"]
    assert body["required"] is True
    assert set(body["content"]) == ACCEPTED_MEDIA_TYPES
    for media_type, declared in body["content"].items():
        assert declared["schema"] == {"type": "string", "format": "binary"}, media_type
    # Not multipart, and not JSON: both would be a different contract entirely.
    assert "multipart/form-data" not in body["content"]
    assert "application/json" not in body["content"]


def test_get_icon_declares_the_image_success_response(snapshot):
    """The download is bytes on success and the JSON envelope on refusal."""
    responses = snapshot["paths"][ICON_PATH]["get"]["responses"]
    assert set(responses["200"]["content"]) == {"image/png"}
    assert responses["200"]["content"]["image/png"]["schema"] == {
        "type": "string",
        "format": "binary",
    }
    # The generic 404 stays model-free: its `error.code` is `HTTP_ERROR`, which is not a
    # member of `DeliveryErrorCode`, so a coded envelope here would be a false schema.
    assert "content" not in responses["404"]


def test_the_declaration_does_not_give_fastapi_a_body_to_read():
    """The invariant the declaration could have quietly broken.

    `openapi_extra` is merged into the generated document and never reaches the request
    pipeline. A `bytes`/`Body(...)`/`UploadFile` parameter would read and buffer the
    upload before `write_user` and `_require_icon_authority` run — so the assertion is
    that FastAPI still resolved **no** body field for this route, which is what makes
    "authorization strictly before any byte is read" true rather than aspirational.
    """
    from backend.app.platform.delivery import icon_routes

    put = [
        route
        for route in icon_routes.router.routes
        if getattr(route, "path", None) == ICON_PATH and "PUT" in getattr(route, "methods", ())
    ]
    assert len(put) == 1, "exactly one PUT /icon route"
    assert put[0].body_field is None, (
        "PUT /icon must declare no body parameter — the OpenAPI body comes from "
        "openapi_extra, which FastAPI never reads a request with"
    )
    assert put[0].openapi_extra == icon_routes.ICON_REQUEST_BODY


# --- 2. The gate's exit codes ------------------------------------------------------


@pytest.fixture
def artifact_copy(tmp_path: Path) -> Path:
    """Every checked-in contract artifact, copied. The repo tree is never mutated."""
    sandbox = tmp_path / "artifacts"
    (sandbox / "typescript").mkdir(parents=True)
    shutil.copy(SNAPSHOT, sandbox / "openapi.json")
    for source in (CONTRACTS / "typescript").iterdir():
        shutil.copy(source, sandbox / "typescript" / source.name)
    return sandbox


def _run(script: str, target: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(CONTRACTS / script), str(target)],
        capture_output=True,
        text=True,
        timeout=900,
    )


@pytest.mark.skipif(not _have("npx", "node"), reason="needs npx and node")
def test_a_compile_error_exits_distinctly_from_a_missing_tool(artifact_copy):
    """The injected-error proof.

    `tsc` exits 2 on diagnostics and `typecheck.sh` reserves 2 for "npx is missing", so
    before the fix this exact injection reported itself as a tooling problem — and the
    gate's own exit code said "nothing was checked" rather than "this is broken".
    """
    client = artifact_copy / "typescript" / "client.ts"
    client.write_text(client.read_text() + '\nconst injected: number = "not a number";\n')

    result = _run("typecheck.sh", artifact_copy)
    assert result.returncode == EXIT_FAILED, result.stdout + result.stderr
    assert result.returncode != EXIT_NO_TOOL
    assert "does not type-check" in result.stderr


@pytest.mark.skipif(not _have("npx", "node"), reason="needs npx and node")
def test_a_compile_error_always_fails_the_drift_gate(artifact_copy):
    """And it must never be swallowed by the caller either."""
    client = artifact_copy / "typescript" / "client.ts"
    client.write_text(client.read_text() + '\nconst injected: number = "not a number";\n')

    result = _run("check_drift.sh", artifact_copy)
    assert result.returncode == EXIT_FAILED, result.stdout + result.stderr
    # The *reason* matters: the snapshot and the generated types are untouched copies, so
    # a plain "DRIFT" could also mean the diff failed and the client was never compiled.
    assert "no longer type-checks" in result.stdout, result.stdout + result.stderr


@pytest.mark.skipif(not _have("npx", "node"), reason="needs npx and node")
def test_a_runtime_regression_fails_the_gate_with_its_own_code(artifact_copy):
    """A client that compiles perfectly can still put the wrong bytes on the wire.

    The injection here type-checks: the `query` option stays typed and the call sites
    stay valid, the serialized value is simply dropped. Only the runtime half can see it,
    and it must still fail the gate — under its own code, not as "skipped".
    """
    client = artifact_copy / "typescript" / "client.ts"
    original = client.read_text()
    broken = original.replace(
        "buildQuery(options.query as Record<string, unknown> | undefined)", '""'
    )
    assert broken != original, "the query serialization call moved — update this test"
    client.write_text(broken)

    result = _run("typecheck.sh", artifact_copy)
    assert result.returncode == EXIT_RUNTIME, result.stdout + result.stderr
    assert "client runtime assertions failed" in result.stdout + result.stderr

    drift = _run("check_drift.sh", artifact_copy)
    assert drift.returncode == EXIT_FAILED, drift.stdout + drift.stderr
    assert "runtime behaviour is wrong" in drift.stdout


def test_no_script_reads_the_status_of_a_negated_command():
    """`$?` inside `if ! cmd; then` is the *negation's* status, which is always 0.

    Both exit-code branches in `check_drift.sh` were written that way and could never
    fire. The shape is invisible on review, so it is gated instead of remembered.
    """
    for name in ("check_drift.sh", "typecheck.sh", "generate.sh"):
        text = (CONTRACTS / name).read_text()
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            assert '"$?"' not in stripped, f"{name}: {stripped}"


def test_every_contract_script_is_executable_and_documents_its_exit_codes():
    for name in ("generate.sh", "check_drift.sh", "typecheck.sh"):
        script = CONTRACTS / name
        assert script.stat().st_mode & 0o100, f"{name} must be executable"
        text = script.read_text()
        assert "## Exit codes" in text, f"{name} must document what its codes mean"
        # The two codes every caller branches on, named rather than written inline.
        assert "EXIT_NO_TOOL=2" in text, name


def test_the_json_methods_exclude_the_binary_operations():
    """The reciprocal of the binary helpers, as a cheap non-node guard.

    `putBinary`/`getBinary` being typed is only half of it: the JSON methods have to
    refuse the same operations, or a caller can still parse a PNG as JSON (`client.get`)
    or send an empty body for a required upload (`client.request("put", ...)`). The
    compile-time half is proven by the `@ts-expect-error` lines in `typecheck.ts`, which
    `typecheck.sh` enforces; this asserts the machinery exists and is derived from the
    snapshot rather than keyed on a hard-coded route string.
    """
    client = (CONTRACTS / "typescript" / "client.ts").read_text()
    assert "ApiJsonMethod" in client and "ApiJsonRoutesWith" in client
    # The wrappers take the JSON-only route unions, not the unfiltered ones.
    for wrapper in ("get<", "create<", "update<", "remove<"):
        line = next(ln for ln in client.splitlines() if ln.strip().startswith(wrapper))
        assert "ApiJsonRoutesWith" in line, line
    # `request` narrows its method the same way.
    assert "M extends ApiJsonMethod<P>" in client
    # And the runtime refusal runs before the fetch, with the fix named in the message.
    assert "refuseBinaryOperation(verb, path);" in client
    assert "putBinary()/getBinary()" in client

    proof = (CONTRACTS / "typescript" / "typecheck.ts").read_text()
    assert proof.count("@ts-expect-error") >= 20
    # The two calls from the review, each immediately under an expect-error directive.
    for call in ('client.get("/api/v1/platform/projects/{project_id}/icon"', 'client.request("put"'):
        index = proof.find(call)
        assert index != -1, call
        preceding = proof[:index].rsplit("\n", 2)[-2]
        assert "@ts-expect-error" in preceding, f"{call}: {preceding}"


def test_a_generated_idempotency_key_is_limited_to_creates_and_the_binary_upload():
    """A generated key on every `PUT` would reach future PUT routes that never asked.

    `PUT /icon` declares `idempotency="required"`, so `putBinary` passes the flag itself;
    the generic path reads `CREATE_METHODS`, which is `POST` only — as it was at 97e3dd7.
    """
    client = (CONTRACTS / "typescript" / "client.ts").read_text()
    create_methods = [ln for ln in client.splitlines() if ln.startswith("const CREATE_METHODS")]
    assert create_methods == ['const CREATE_METHODS = new Set(["POST"]);'], create_methods
    assert "KEY_REQUIRED_METHODS" not in client


def test_the_runtime_client_test_is_part_of_the_checked_in_contract():
    """`check_drift.sh` copies the hand-written sources into its temp dir; a file left
    out of that list would be type-checked in place against stale types, or not at all."""
    drift = (CONTRACTS / "check_drift.sh").read_text()
    for source in ("client.ts", "typecheck.ts", "client.runtime.ts", "tsconfig.runtime.json"):
        assert (CONTRACTS / "typescript" / source).exists(), source
        assert source in drift, f"check_drift.sh does not copy typescript/{source}"
