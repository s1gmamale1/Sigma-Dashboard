#!/usr/bin/env bash
# Regenerate the platform API contract artifacts in place.
#
# Run this after an intentional API change, then commit the result. `check_drift.sh`
# is the same work into a temp dir plus a diff, so the two must stay in step.
#
# ## Exit codes
#
# The same convention `typecheck.sh` documents, for the same reason: `npx` propagates the
# exit code of whatever it ran, so a generator that failed for a real reason could arrive
# as a 2 and be read as "node is missing". Every status is translated here.
#
#   0  the artifacts were written
#   1  a tool was present but failed
#   2  npx is missing; typescript/api.d.ts was not written
set -euo pipefail

readonly EXIT_FAILED=1
readonly EXIT_NO_TOOL=2

# Pinned exactly: a floating version would make the drift check report differences that
# are really just a new generator release.
GENERATOR="openapi-typescript@7.4.2"

# Determinism: no timezone drift, no npx update banner on stdout.
export TZ=UTC
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-0}"
export npm_config_update_notifier=false
export npm_config_fund=false
export npm_config_audit=false

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/.." && pwd)"
out="${1:-$here}"
mkdir -p "$out/typescript"

cd "$repo"
# `uv run` does not put the project root on sys.path the way pytest's rootdir does, and
# `backend` is a plain package, not an installed distribution.
rc=0
PYTHONPATH="$repo" uv run -q --with-requirements requirements.txt \
  python contracts/_snapshot.py "$out/openapi.json" || rc=$?
if [ "$rc" != "0" ]; then
  echo "the OpenAPI snapshot could not be built (exit $rc)" >&2
  exit "$EXIT_FAILED"
fi

if ! command -v npx >/dev/null 2>&1; then
  echo "npx not found: skipped typescript/api.d.ts (install node or run on a machine with it)" >&2
  exit "$EXIT_NO_TOOL"
fi

rc=0
npx --yes "$GENERATOR" "$out/openapi.json" \
  --output "$out/typescript/api.d.ts" \
  --root-types || rc=$?
if [ "$rc" != "0" ]; then
  echo "$GENERATOR failed (exit $rc)" >&2
  exit "$EXIT_FAILED"
fi
echo "generated $out/typescript/api.d.ts with $GENERATOR"
