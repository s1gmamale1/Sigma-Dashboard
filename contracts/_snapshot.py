"""Write the OpenAPI snapshot deterministically. Shared by generate.sh and the tests.

The document must not depend on the machine it was generated on, so the app is built
with fixed settings: `app_name` lands in `info.title`, and a local `SIGMA_APP_NAME`
would otherwise show up as drift that is really just somebody's shell.
"""

import json
import os
import sys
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


def openapi_document() -> dict:
    """`create_app().openapi()` under the fixed settings above."""
    for name, value in SNAPSHOT_ENV.items():
        os.environ[name] = value
    # Imported after the environment is fixed: `get_settings` is cached on first call.
    from backend.app.config import get_settings
    from backend.app.main import create_app

    get_settings.cache_clear()
    try:
        return create_app().openapi()
    finally:
        get_settings.cache_clear()


def render(document: dict) -> str:
    """Sorted keys, 2-space indent, trailing newline — a reviewable, stable diff."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(openapi_document()), encoding="utf-8")
    print(f"wrote {target}")
