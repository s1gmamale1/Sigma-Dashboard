# `contracts/` — the contract of record for the platform API

This directory, not a hand-written type file, is what the platform API *is*.

The legacy repo shows the cost of skipping it: a hand-maintained `web/src/lib/types.ts`
beside a dead generated `frontend/src/lib/openapi.d.ts` (`WISHLIST.md`). W4 fixes the
direction of generation for the `/api/v1/platform` namespace — the server's OpenAPI
document is the source, and the TypeScript is generated from it. `web/` adopting these
types is Michelangelo's work in W5; until then `web/src/lib/types.ts` still exists, but it
is no longer the contract.

| Path | What it is |
|---|---|
| `openapi.json` | Snapshot of `create_app().openapi()`, sorted keys and 2-space indent so diffs are reviewable |
| `typescript/api.d.ts` | Types generated from the snapshot by `openapi-typescript`. Types only — no runtime code |
| `typescript/client.ts` | Thin hand-written fetch wrapper over those types: route/method/params/body type-checked against `api.d.ts`, envelope unwrapping, `ETag`→`If-Match` threading, `Idempotency-Key` generation, CSRF, typed `error.code` |
| `typescript/typecheck.ts` | Compile-time proof of the above. Nothing runs: each `@ts-expect-error` asserts that a wrong route, verb, path parameter or body **fails to compile** |
| `typescript/tsconfig.json` | `strict`, `noEmit`. The three files above are its whole program |
| `generate.sh` | Regenerates the snapshot and the types in place |
| `typecheck.sh` | Type-checks `client.ts` + `typecheck.ts` against `api.d.ts` with a pinned `tsc`. Exits **2**, not 1, when `npx` is missing |
| `check_drift.sh` | Regenerates into a temp dir, diffs against what is checked in, then type-checks the checked-in client against the *freshly generated* types. Prints the diff and exits **1** on any difference |

## Running it

```bash
./contracts/generate.sh      # regenerate in place, after an intentional API change
./contracts/typecheck.sh     # just the client type-check
./contracts/check_drift.sh   # verify every checked-in artifact still matches the code
```

`check_drift.sh` runs `typecheck.sh` as its third artifact check. The client is not
generated, so it cannot drift by diff — it drifts by no longer compiling against the
generated types, which is why the compiler, not a diff, is the gate for it.

`check_drift.sh` is a **local gate**, run by the author and by Raphael. It is not a CI
workflow: `.github/` is deliberately untouched in W4.

## Determinism

A drift check is worthless if it reports a difference for a reason other than drift, so
both scripts pin everything that could vary:

- The generator version is pinned exactly — `openapi-typescript@7.4.2`, no `^`, no `latest`
  — in `GENERATOR` in both scripts, and `check_drift.sh` fails if the two disagree. The
  compiler is pinned the same way (`typescript@5.6.3` in `typecheck.sh`): a floating `tsc`
  would make the `@ts-expect-error` assertions report compiler releases as drift.
- The snapshot is written with `sort_keys=True`, `indent=2` and a trailing newline, so key
  order never depends on dict insertion order.
- `SOURCE_DATE_EPOCH` and `TZ=UTC` are exported, and `npm_config_update_notifier=false`
  silences the only thing npx writes to stdout unprompted.
- The app is built with fixed settings (`SIGMA_*` env vars below), because the OpenAPI
  document would otherwise carry whatever `app_name` the local environment happens to set.
- No network is needed on a warm npm cache; on a cold one `npx` fetches exactly the pinned
  version.

## When the TypeScript generator is unavailable

`generate.sh` and `check_drift.sh` need `npx`. The pytest suite deliberately does **not**:
`backend/tests/test_w4_contracts.py` checks the OpenAPI snapshot (the half that matters for
a Python change, and the half that is fast), and `check_drift.sh` checks everything
including the generated types and the client type-check. A machine without node still gets
the snapshot checked.
