#!/usr/bin/env bash
# Type-check the hand-written client against the generated `api.d.ts`.
#
# `typescript/typecheck.ts` is the proof: every `@ts-expect-error` in it asserts that
# the line below it does *not* compile, so a client that drifted back to `path: string`
# fails here instead of passing. Nothing is emitted and nothing is run.
#
# Run standalone, or as the third artifact check inside `check_drift.sh`.
set -euo pipefail

# Pinned, for the same reason the generator is: a floating compiler would make this
# gate report differences that are really just a new release.
TYPESCRIPT="typescript@5.6.3"

export TZ=UTC
export npm_config_update_notifier=false
export npm_config_fund=false
export npm_config_audit=false

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Defaults to the artifacts checked in beside this script. `check_drift.sh` passes a
# temp dir holding the *freshly generated* api.d.ts plus a copy of the checked-in
# client, so the same compiler settings answer "does the client match the code?".
target="$(cd "${1:-$here}" && pwd)"

if ! command -v npx >/dev/null 2>&1; then
  echo "npx not found: skipped the client type-check (install node to run it)" >&2
  exit 2
fi

npx --yes --package "$TYPESCRIPT" -- tsc --project "$target/typescript/tsconfig.json"
echo "$target/typescript/client.ts type-checks against api.d.ts ($TYPESCRIPT)"
