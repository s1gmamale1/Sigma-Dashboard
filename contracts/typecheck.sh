#!/usr/bin/env bash
# Type-check the hand-written client against the generated `api.d.ts`, then run it.
#
# `typescript/typecheck.ts` is the compile-time proof: every `@ts-expect-error` in it
# asserts that the line below it does *not* compile, so a client that drifted back to
# `path: string` fails here instead of passing. `typescript/client.runtime.ts` is the
# runtime half: it drives the client against a fake `fetch` and checks the query string,
# the binary upload and download and the multipart document uploads — behaviour no type
# can prove.
#
# Run standalone, or as the third artifact check inside `check_drift.sh`.
#
# ## Exit codes
#
# A caller has to be able to tell "nothing was checked" from "the check failed", and the
# second must never be mistaken for the first. `tsc` itself exits **2** when it finds
# diagnostics, which is exactly the code this script used to reserve for a missing `npx`
# — so a genuine compile error was reported upstream as "install node" and the gate
# passed. Every tool's status is therefore captured and translated here; nothing is
# allowed to propagate its own convention.
#
#   0  the client compiles and behaves
#   1  it does not compile (or the config is broken) — always a gate failure
#   2  npx or node is missing; nothing was checked
#   3  it compiles but its runtime behaviour is wrong — always a gate failure
set -euo pipefail

readonly EXIT_FAILED=1
readonly EXIT_NO_TOOL=2
readonly EXIT_RUNTIME=3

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

for tool in npx node; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "$tool not found: skipped the client type-check (install node to run it)" >&2
    exit "$EXIT_NO_TOOL"
  fi
done

build="$(mktemp -d)"
trap 'rm -rf "$build"' EXIT

# `|| rc=$?` instead of plain invocation: under `set -e` a failure would otherwise exit
# with *tsc's* code, and tsc's 2 means "diagnostics", not "missing tool".
rc=0
npx --yes --package "$TYPESCRIPT" -- tsc --project "$target/typescript/tsconfig.json" || rc=$?
if [ "$rc" != "0" ]; then
  echo "$target/typescript/client.ts does not type-check against api.d.ts (tsc exit $rc)" >&2
  exit "$EXIT_FAILED"
fi
echo "$target/typescript/client.ts type-checks against api.d.ts ($TYPESCRIPT)"

# The runtime half. Compiled from its own tsconfig (CommonJS, emitting) into a temp dir,
# so nothing is written beside the sources and `node` can execute it directly.
rc=0
npx --yes --package "$TYPESCRIPT" -- tsc \
  --project "$target/typescript/tsconfig.runtime.json" --outDir "$build" || rc=$?
if [ "$rc" != "0" ]; then
  echo "$target/typescript/client.runtime.ts does not compile (tsc exit $rc)" >&2
  exit "$EXIT_FAILED"
fi

rc=0
node "$build/client.runtime.js" || rc=$?
if [ "$rc" != "0" ]; then
  echo "the client's runtime behaviour does not match the contract (node exit $rc)" >&2
  exit "$EXIT_RUNTIME"
fi
