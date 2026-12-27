#!/usr/bin/env bash
# Fail if the checked-in contract artifacts no longer match the code.
#
# Regenerates into a temp dir and diffs. Prints the diff and exits 1 on any difference,
# 0 when clean. A local gate, run by the author and by Raphael — `.github/` is untouched.
set -euo pipefail

GENERATOR="openapi-typescript@7.4.2"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Which artifacts to compare the freshly generated ones against. Defaults to the ones
# checked in beside this script; a directory argument lets a test point it at a copy
# without touching the repo tree.
checked_in="$(cd "${1:-$here}" && pwd)"

# The two scripts must pin the same generator, or "no drift" would mean nothing.
if ! grep -qF "GENERATOR=\"$GENERATOR\"" "$here/generate.sh"; then
  echo "check_drift.sh and generate.sh pin different generator versions" >&2
  exit 1
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

status=0
if ! "$here/generate.sh" "$tmp" >"$tmp/generate.log" 2>&1; then
  if [ "$?" = "2" ] || grep -q "npx not found" "$tmp/generate.log"; then
    echo "npx is required for the full drift check (the OpenAPI half is also covered by pytest)" >&2
  fi
  cat "$tmp/generate.log" >&2
  exit 1
fi

for artifact in openapi.json typescript/api.d.ts; do
  if [ ! -f "$checked_in/$artifact" ]; then
    echo "DRIFT: $artifact is not checked in"
    status=1
    continue
  fi
  if ! diff -u "$checked_in/$artifact" "$tmp/$artifact" \
      --label "contracts/$artifact (checked in)" --label "contracts/$artifact (regenerated)"; then
    echo "DRIFT: $artifact differs from the code"
    status=1
  fi
done

# Third artifact: the hand-written client. It is not generated, so it cannot "drift" by
# diff — it drifts by no longer compiling against the generated types. Type-check the
# *checked-in* client and its `@ts-expect-error` proof against the *freshly generated*
# api.d.ts, which is the question that matters: does the client still match the code?
for source in client.ts typecheck.ts tsconfig.json; do
  if [ ! -f "$checked_in/typescript/$source" ]; then
    echo "DRIFT: typescript/$source is not checked in"
    status=1
  else
    cp "$checked_in/typescript/$source" "$tmp/typescript/$source"
  fi
done
if [ "$status" = "0" ]; then
  if ! "$here/typecheck.sh" "$tmp"; then
    rc="$?"
    if [ "$rc" = "2" ]; then
      echo "npx is required for the client type-check" >&2
    else
      echo "DRIFT: typescript/client.ts no longer type-checks against the generated api.d.ts"
      status=1
    fi
  fi
fi

if [ "$status" = "0" ]; then
  echo "contracts are in sync (openapi.json, typescript/api.d.ts, typescript/client.ts; $GENERATOR)"
fi
exit "$status"
