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
| `typescript/client.ts` | Thin hand-written fetch wrapper over those types: route/method/params/**query**/body type-checked against `api.d.ts`, envelope unwrapping, `ETag`→`If-Match` threading, `Idempotency-Key` generation, CSRF, typed `error.code`, and the two binary icon routes |
| `typescript/typecheck.ts` | Compile-time proof of the above. Nothing runs: each `@ts-expect-error` asserts that a wrong route, verb, path parameter, filter or body **fails to compile** |
| `typescript/client.runtime.ts` | Runtime proof. Drives the client against a fake `fetch` and checks the query string, the binary upload and download, the JSON client's refusal of a binary operation, and which methods generate an `Idempotency-Key` — behaviour no type can prove |
| `typescript/tsconfig.json` | `strict`, `noEmit`. The four files above are its whole program |
| `typescript/tsconfig.runtime.json` | The same settings emitting CommonJS, so `client.runtime.ts` can be compiled into a temp dir and executed by `node` |
| `generate.sh` | Regenerates the snapshot and the types in place |
| `typecheck.sh` | Type-checks `client.ts` + `typecheck.ts` against `api.d.ts` with a pinned `tsc`, then compiles and **runs** `client.runtime.ts` |
| `check_drift.sh` | Regenerates into a temp dir, diffs against what is checked in, then type-checks and runs the checked-in client against the *freshly generated* types. Prints the diff and exits **1** on any difference |

## Running it

```bash
./contracts/generate.sh      # regenerate in place, after an intentional API change
./contracts/typecheck.sh     # just the client type-check
./contracts/check_drift.sh   # verify every checked-in artifact still matches the code
```

`check_drift.sh` runs `typecheck.sh` as its third artifact check. The client is not
generated, so it cannot drift by diff — it drifts by no longer compiling against the
generated types, which is why the compiler, not a diff, is the gate for it.

## Exit codes

A caller has to be able to tell **"nothing was checked"** from **"the check failed"**, and
the second must never be readable as the first. All three scripts share one convention:

| Code | Meaning |
|---|---|
| `0` | Everything checked matches the code |
| `1` | A real failure: drift, a client that no longer compiles, a tool that was present and failed |
| `2` | `npx` or `node` is missing — nothing beyond the Python-side checks was verified |
| `3` | (`typecheck.sh` only) the client compiles but its **runtime** behaviour is wrong |

This is load-bearing, not bookkeeping. `tsc` reports its own diagnostics as exit **2**,
which is the code `typecheck.sh` reserves for a missing `npx`, so a genuine compile error
used to come back from the gate as "install node" — and `check_drift.sh`'s two attempts to
read that code were written as `$?` inside `if ! cmd; then`, where `$?` is the
**negation's** status and is therefore always `0`. Every script now captures each tool's
status into a variable and translates it; nothing propagates its own convention.
`backend/tests/test_w5_client_contract.py` injects a compile error and a runtime-only
regression into a *copy* of the artifacts and asserts the codes `1` and `3` come back, and
that both fail `check_drift.sh`.

## Query parameters and binary routes

The client types `query` from each operation's declared query parameters and serializes it
into the URL, skipping `undefined` and `null` — omitting a filter is how this API spells
"no filter", and `?status=null` would fail the route's own pattern. A route with a
*required* query parameter (`GET /api/v1/reports/daily`) requires it at compile time.

The two project-icon routes move raw image bytes, so they have their own methods:

```ts
await client.putBinary("/api/v1/platform/projects/{project_id}/icon", {
  params: { project_id: 7 }, body: pngBytes, contentType: "image/png", ifMatch: etag,
});
const image = await client.getBinary("/api/v1/platform/projects/{project_id}/icon", {
  params: { project_id: 7 },
});  // image.data is a Uint8Array
```

Both are restricted, by type, to the routes the snapshot declares as binary
(`ApiBinaryUploadRoute` / `ApiBinaryDownloadRoute`), so neither can be aimed at a JSON
route and a second binary route would be accepted without editing the client. *Errors* on
both routes are still parsed as the `{data, meta, error}` envelope.

**The exclusion is reciprocal, and that half matters just as much.** Dedicated binary
helpers do not stop the JSON methods from accepting the same operations, and both of these
used to compile:

```ts
client.get(iconRoute, { params: { project_id: 7 } });           // parses a PNG as JSON
client.request("put", iconRoute, { params: { project_id: 7 } }); // sends no body at all
```

The first throws a bare `SyntaxError` on a *successful* response; the second omits the
upload entirely, because `ApiRequestBody` only ever looks at `application/json` and so
reports "no body" for a body the server declares as required. So `request` narrows its
method to `ApiJsonMethod<P>` and the four wrappers take `ApiJsonRoutesWith<M>` — both
computed from the snapshot, both the exact complement of the binary helpers' route unions.
`DELETE /icon` stays available to `client.remove`: only the icon's `GET` and `PUT` move
bytes. A caller that reaches a JSON method through a cast or plain JavaScript is refused at
runtime too, **before anything is sent**, by `BINARY_OPERATIONS` — a runtime map whose type
is computed from the snapshot, so a route that gains or loses a binary operation makes its
initializer a compile error rather than letting it go stale.

An `Idempotency-Key` is generated automatically on `POST` and on `putBinary` (because
`PUT /icon` declares `idempotency="required"`), and **nowhere else**. The flag is passed
into the header builder rather than read off the verb: deriving it from `PUT` would hand a
generated key to every future `PUT` route as well. A caller's own `idempotencyKey` is still
forwarded on any method.

The `PUT /icon` request body is declared through FastAPI's `openapi_extra`, not a body
parameter: a parameter would make the framework read and buffer the upload **before**
authentication, CSRF and object authority run, which is the one ordering the icon route
exists to protect. The document gains the body; the route still reads the stream itself.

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
