# ADR 0003 — Server-side sessions, CSRF and cookie auth for browsers; `X-Viper-Token` allowlisted to legacy endpoints

- **Status:** Proposed
- **Date:** 2026-12-25
- **Deciders:** Leo (owner, decides) · Jorvis (coordinator) · Leonardo (backend lane, author, owns
  auth and data contracts) · Donatello (systems lane, reverse proxy and rate-limit infrastructure) ·
  Michelangelo (frontend lane, login and session UX) · Raphael (gate)
- **Product-truth:** Spec-only

## Context

### Browser auth today

The legacy app issues a JWT from `POST /api/v1/auth/login` (`backend/app/routes.py:184-224`),
signed with `SIGMA_JWT_SECRET` and valid for 480 minutes by default
(`backend/app/auth.py:47-54`, `backend/app/config.py:12-14`). The browser
stores it in `localStorage` under `sigma-token` and reads it back on every start
(`frontend/src/App.tsx:66-74`). Every request re-resolves the user from the database so
role changes and disables take effect immediately
(`backend/app/auth.py:57-84`), and access is enforced in three dependency tiers —
view / edit / admin (`backend/app/auth.py:95-114`) — over seven guardable areas
(`backend/app/permissions.py:16-24`) whose map also feeds `/auth/me` for nav gating
(`backend/app/permissions.py:36-38`).

The legacy wishlist flags the storage choice itself as **high / P1**: "admin JWT in `localStorage`,
8h lifetime — XSS-exfiltratable", with httpOnly cookie named as the fix
(`WISHLIST.md:77-78`). A bearer token in `localStorage` is readable by any script on the
page, cannot be revoked server-side before expiry, and lives for eight hours.

The Nov 17 2026 platform plan reached the same conclusion independently: revocable server-side
sessions in HttpOnly cookies, CSRF protection, login rate limiting, no tokens in browser storage,
and generic not-found for unauthorized objects (`docs/platform/ARCHITECTURE.md:25-26`). It records
that shape as built and accepted in local development, PostgreSQL-backed and cookie-only
(`docs/platform/STATUS.md:23-24`) — corroboration of the design; none of that code is in this repo.

### Machine auth today

The Viper ingest agent authenticates with a single shared secret, `X-Viper-Token`, declared as an
API-key header scheme (`backend/app/auth.py:17-21`) and compared in constant time against
`SIGMA_VIPER_TOKEN` (`backend/app/auth.py:117-132`,
`backend/app/config.py:18`). It guards the `/viper/*` upsert endpoints
(`backend/app/routes.py:741-817`) and, via `require_edit_or_viper`, the on-demand attendance
import (`backend/app/auth.py:135-158`, `backend/app/routes.py:893-906`). The same
secret is accepted as either the header **or** a bearer token
(`backend/app/auth.py:129`, `:149`), and the documented contract says so
(`docs/API.md:37-38`). Any holder of that secret is fully Viper.

### Why the two cannot be solved together

Viper is a machine client we have committed to keeping working through the rebuild; browsers are
where the XSS exposure lives. The fix for one is not the fix for the other.

## Decision

### Browsers

1. **Server-side sessions stored in PostgreSQL**, revocable, with explicit expiry and a recorded
   last-used time. Revoking a session takes effect on the next request.
2. **Session cookie: `HttpOnly; Secure; SameSite=Lax`.** No token is written to `localStorage`,
   `sessionStorage`, or any other browser storage. The legacy `sigma-token` key is retired for
   browsers. `POST /api/v1/platform/auth/login` and `GET /api/v1/platform/auth/session` return user
   fields flat in `data` (not under `data.user`), with `csrf_token` beside them on login.
3. **CSRF token** required on every state-changing request, checked against the session.
4. **Login rate limiting**, extending the per-client limiter already applied at
   `backend/app/routes.py:203-208`.
5. **Frontend and API on one origin behind a reverse proxy**, which is what makes a `SameSite=Lax`
   cookie arrive at all. The legacy process already serves SPA and API together
   (`backend/app/main.py:162-167`), so the proxy preserves that property rather than
   introducing it.
6. **Unauthorized objects return a generic not-found**, not 403 — existence is not disclosed
   (`docs/platform/ARCHITECTURE.md:26`). The one deliberate exception is the temp-password marker the
   legacy frontend relies on to distinguish "rotate your password" from an ordinary refusal
   (`backend/app/auth.py:24-26`, `:87-92`); it carries no object information.
7. **Accounts carry over.** Existing user ids and bcrypt hashes are preserved
   (`backend/app/models.py:23-31`, hashing at
   `backend/app/auth.py:29-34`); nobody is forced to re-register. Legacy roles
   admin/manager/viewer (`backend/app/models.py:13`) map explicitly to platform roles —
   **manager does not become project lead automatically** — and `Person` stays distinct from `User`
   (`backend/app/models.py:16-18`).

### Machines

8. **`X-Viper-Token` is kept ONLY for an allowlist of legacy `/api/v1/viper/*` endpoints**, plus the
   dual-auth import endpoint it already guards
   (`backend/app/routes.py:741-817`, `:893-906`). It **never** grants platform access: no
   `/api/v1/platform` route accepts it, under any header or bearer form. (Any `/api/v1/viper/probe`
   endpoint referenced in tests is registered only inside the test suite, not in production.)
9. **The bearer-equivalence is narrowed.** Accepting the Viper secret as a bearer token
   (`backend/app/auth.py:129`, `:149`) stays only where the recorded contract already
   requires it (`docs/API.md:37-38`), and is not extended to anything new.
10. **Scoped service clients replace shared secrets** for new automation at W8 (ADR 0005 context,
    `docs/platform/API-AND-AUTOMATION.md:20-21`). The Viper allowlist narrows over time; it never
    widens.

### Platform write conventions

11. **Every `/api/v1/platform` write requires `If-Match`**; a missing header returns **428** (Precondition Required) and a stale version returns **412**.
12. **Every platform write accepts an `Idempotency-Key`** so a retry produces one effect
    (`docs/platform/API-AND-AUTOMATION.md:8`).
13. Legacy `/api/v1` keeps its existing semantics and envelope unchanged
    (`docs/platform/ARCHITECTURE.md:21`, `backend/app/main.py:116-122`).
14. **Authentication alone grants no write authority** (`docs/platform/ARCHITECTURE.md:20`);
    authorization is a separate check, driven by one server-side role→area map that feeds both API
    enforcement and navigation gating, as `/auth/me` does today
    (`backend/app/permissions.py:36-38`).

## Alternatives considered

- **Keep the JWT, move it to an HttpOnly cookie, do nothing else.** Rejected: it closes the XSS
  read but not revocation — a stolen or stale JWT stays valid until `exp`
  (`backend/app/auth.py:47-54`). Server-side sessions give both.
- **Keep the JWT in `localStorage` with a shorter TTL and a CSP.** Rejected: the wishlist lists both
  as partial mitigations (`WISHLIST.md:77-78`); neither removes a readable credential
  from the page.
- **Refresh-token rotation with short-lived access tokens.** Rejected as unnecessary complexity for
  a single-origin internal app behind one reverse proxy; it also keeps a token in the browser.
- **`SameSite=Strict`.** Rejected: it breaks ordinary inbound navigation into the app, and `Lax` plus
  a CSRF token covers the cross-site write risk.
- **Cross-origin API with CORS credentials.** Rejected: more fragile cookie behavior for no benefit,
  given the legacy app is already single-origin (`backend/app/main.py:162-167`).
- **Drop `X-Viper-Token` immediately and move Viper to scoped clients in W1.** Rejected: it would
  break the agent before the contract corpus exists. Narrow first, replace at W8.
- **Extend `X-Viper-Token` to platform endpoints "temporarily".** Rejected outright: one shared
  secret would grant write authority over delivery data, which is the opposite of the authority
  model.

## Consequences

**Positive**

- The high/P1 `localStorage` finding (`WISHLIST.md:77-78`) is planned to be closed by
  design, not mitigated.
- Sessions become revocable. Legacy already re-checks `active` on every request, so disabling an
  account works today; the gap the current `exp`-bound token leaves is revoking one session or forcing
  a sign-out.
- CSRF, rate limiting and same-origin are decided once in W1 instead of per feature.
- `If-Match`/412 plus `Idempotency-Key` give every later wave — delivery, documents, automation —
  the same safe-retry and conflict semantics.
- The platform's blast radius from the shared Viper secret is zero by construction.

**Negative**

- The reverse proxy becomes required infrastructure for local development as well as deployment;
  developers can no longer run frontend and API on two arbitrary ports.
- CSRF handling must be threaded through every write path in the frontend, including automation-ish
  flows, which is real W1 and W5 work.
- A session table adds write volume and needs an expiry-reaping job (the job table, ADR 0002).
- The legacy JWT path keeps running until cutover (ADR 0004), so two auth models coexist for several
  waves and must be tested separately.
- Generic not-found makes some debugging harder; errors will need correlation ids to compensate.

## Follow-ups

- W1 (Leonardo): session store, cookie issuance and revocation, CSRF, login rate limit; tests for a
  cross-site write refusal and a rate-limit trip.
- W1 (Leonardo): the `X-Viper-Token` allowlist, written down as data and asserted by test — every
  platform route refuses it.
- W1 (Leonardo): Viper contract corpus recorded from the legacy API before anything moves
  (`backend/app/routes.py:104`, `docs/API.md:15-29`).
- W1 (Leonardo): explicit legacy→platform role mapping, with a test that manager is not a lead.
- W1 (Donatello): same-origin reverse proxy for development and test environments.
- W3 (Leonardo): one server-side role→area map replacing
  `backend/app/permissions.py`, feeding both enforcement and nav.
- W4 (Leonardo): `If-Match`/412 and `Idempotency-Key` across `/api/v1/platform`, with concurrent and
  replay tests.
- W8 (Leonardo): scoped service clients; begin narrowing the Viper allowlist.
- Carried from legacy, for the wave that touches auth tests: the auth test gaps at
  `WISHLIST.md:93-94`.
