#!/usr/bin/env bash
# Fail if the checked-in contract artifacts no longer match the code.
#
# Regenerates into a temp dir and diffs. Prints the diff and exits 1 on any difference,
# 0 when clean. A local gate, run by the author and by Raphael — `.github/` is untouched.
#
# ## Exit codes
#
# Shared with `generate.sh` and `typecheck.sh`:
#
#   0  every artifact matches the code
#   1  drift: a diff, a client that no longer compiles, or a client that misbehaves
#   2  npx or node is missing; nothing beyond the Python-side checks was verified
#
# The distinction is the whole point. The two helpers report a missing tool as 2, and
# `tsc` reports *diagnostics* as 2 as well — so this script used to read a real compile
# error as "install node" and pass. Both helpers now translate their tools' statuses, and
# every status is captured into a variable here: `$?` inside `if ! cmd; then` is the
# **negation's** status (always 0), so the `[ "$?" = "2" ]` tests this file used to carry
# could never fire.
set -euo pipefail

readonly EXIT_DRIFT=1
readonly EXIT_NO_TOOL=2

GENERATOR="openapi-typescript@7.4.2"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Which artifacts to compare the freshly generated ones against. Defaults to the ones
# checked in beside this script; a directory argument lets a test point it at a copy
# without touching the repo tree.
checked_in="$(cd "${1:-$here}" && pwd)"

# The two scripts must pin the same generator, or "no drift" would mean nothing.
if ! grep -qF "GENERATOR=\"$GENERATOR\"" "$here/generate.sh"; then
  echo "check_drift.sh and generate.sh pin different generator versions" >&2
  exit "$EXIT_DRIFT"
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

status=0
rc=0
"$here/generate.sh" "$tmp" >"$tmp/generate.log" 2>&1 || rc=$?
if [ "$rc" != "0" ]; then
  cat "$tmp/generate.log" >&2
  if [ "$rc" = "$EXIT_NO_TOOL" ]; then
    echo "npx is required for the full drift check (the OpenAPI half is also covered by pytest)" >&2
    exit "$EXIT_NO_TOOL"
  fi
  exit "$EXIT_DRIFT"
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
for source in client.ts typecheck.ts client.runtime.ts tsconfig.json tsconfig.runtime.json; do
  if [ ! -f "$checked_in/typescript/$source" ]; then
    echo "DRIFT: typescript/$source is not checked in"
    status=1
  else
    cp "$checked_in/typescript/$source" "$tmp/typescript/$source"
  fi
done
if [ "$status" = "0" ]; then
  rc=0
  "$here/typecheck.sh" "$tmp" || rc=$?
  case "$rc" in
    0) ;;
    "$EXIT_NO_TOOL")
      echo "npx and node are required for the client type-check" >&2
      exit "$EXIT_NO_TOOL"
      ;;
    1)
      echo "DRIFT: typescript/client.ts no longer type-checks against the generated api.d.ts"
      status=1
      ;;
    *)
      # Exit 3, or anything unforeseen: it compiled but behaved wrongly, which is a gate
      # failure too. Never silently treated as "skipped".
      echo "DRIFT: typescript/client.ts compiles but its runtime behaviour is wrong (typecheck.sh exit $rc)"
      status=1
      ;;
  esac
fi

if [ "$status" = "0" ]; then
  echo "contracts are in sync (openapi.json, typescript/api.d.ts, typescript/client.ts; $GENERATOR)"
fi
exit "$status"
