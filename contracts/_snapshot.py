"""Write the OpenAPI snapshot deterministically. Shared by generate.sh and the tests.

The document must not depend on the machine it was generated on, so the app is built
with fixed settings: `app_name` lands in `info.title`, and a local `SIGMA_APP_NAME`
would otherwise show up as drift that is really just somebody's shell.
"""

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

#: Fixed settings for a reproducible document. Values are synthetic placeholders; none
#: of them is a credential and none reaches a database.
SNAPSHOT_ENV = {
    "SIGMA_APP_NAME": "Sigma Dashboard",
    "SIGMA_JWT_SECRET": "contract-snapshot-placeholder-secret-0",
    "SIGMA_VIPER_TOKEN": "contract-snapshot-placeholder-token-0",
    "SIGMA_SHEET_SYNC_ENABLED": "false",
    "SIGMA_GOOGLE_CREDENTIALS_PATH": "",
    "SIGMA_FRONTEND_DIST_PATH": "/nonexistent-contract-snapshot",
    "SIGMA_HQ_CONTROL_CREDS_PATH": "",
    "TZ": "UTC",
}


@contextmanager
def _snapshot_environment():
    """Apply the fixed settings, then put the environment back exactly as it was.

    This helper is imported by the test suite, not only by the script, so leaving
    `SIGMA_*` set behind would reconfigure every test that runs afterwards — which is
    precisely what happened: the sheet-sync worker tests that run after
    `test_w4_contracts.py` picked up this module's `SIGMA_SHEET_SYNC_ENABLED=false`
    and its placeholder credentials path. Variables that were absent are deleted
    again rather than set to "", because `Settings` treats those differently.
    """
    from backend.app.config import get_settings

    previous = {name: os.environ.get(name) for name in SNAPSHOT_ENV}
    os.environ.update(SNAPSHOT_ENV)
    # The cache is cleared on the way in *and* out: on the way in so the fixed values
    # are read, on the way out so the next caller re-reads the restored environment
    # instead of this module's placeholders.
    get_settings.cache_clear()
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()


def openapi_document() -> dict:
    """`create_app().openapi()` under the fixed settings, leaving no trace behind."""
    with _snapshot_environment():
        from backend.app.main import create_app

        return create_app().openapi()


def render(document: dict) -> str:
    """Sorted keys, 2-space indent, trailing newline — a reviewable, stable diff."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(openapi_document()), encoding="utf-8")
    print(f"wrote {target}")
