# W1 — Leonardo lane plan (backend: auth + Viper contract)

Branch `wave1/foundation`, cut from main `ccb7b41`. Design authority: ADR 0003; legacy stays
untouched on :8001 (ADR 0004). Product-truth labels: **Built** / **Mocked** / **Spec-only**.

The lane is split across two branches that merge into `wave1/foundation`:

| Piece | Branch | Owner |
|---|---|---|
| 1. This plan | `wave1/foundation` | Leonardo |
| 2. Viper contract corpus | `wave1/leo-viper` (parallel) | Leonardo |
| 3. `X-Viper-Token` allowlist | `wave1/leo-viper` (parallel) | Leonardo |
| 4. Server-side sessions, cookie login, CSRF | `wave1/foundation` | Leonardo |

## 1. Viper contract corpus (parallel branch)

Record today's legacy behavior before anything moves (ROADMAP W1 scope item 6):

- Every legacy `/api/v1/viper/*` endpoint (`attendance`, `report`, `goal`, `project-condition`,
  `evaluation`, `feedback`) and the dual-auth `POST /api/v1/attendance/import-sheet`.
- For each: valid token, missing token, wrong token; the envelope keys are exactly
  `{data, meta, error}`; error shape `{code, message, details}` with `data: null`.
- Pin the recorded bearer-equivalence (`docs/API.md`: a bearer of the same secret also works) only
  where the contract already has it (ADR 0003 decision 9).
- Synthetic fixtures only.

Status on this branch: **Spec-only** (built on `wave1/leo-viper`).

## 2. `X-Viper-Token` allowlist (parallel branch)

The Viper secret is accepted only on `/api/v1/viper/*` and `/api/v1/attendance/import-sheet`;
every other route rejects it, in header or bearer form (ADR 0003 decisions 8–9). The corpus from
piece 1 must stay green unchanged.

Status on this branch: **Spec-only** (built on `wave1/leo-viper`).

## 3. Server-side sessions (this branch)

### Contract

Legacy `POST /api/v1/auth/login` and the bearer JWT stay exactly as they are: the legacy SPA on
:8001 stores that JWT in `localStorage` and sends `Authorization: Bearer`. Removing it would break
the legacy contract, so the session path is added **alongside** it.

New endpoints, all under `/api/v1/platform/auth`, all in the legacy `{data, meta, error}` envelope:

| Method | Path | Behavior |
|---|---|---|
| POST | `/platform/auth/login` | Username + password. Sets the session cookie and a readable CSRF cookie. Body returns the user (`username`, `display_name`, `role`, `permissions`, `must_change_password`) and `csrf_token`. **No access token in the body.** |
| GET | `/platform/auth/session` | Current session user. 401 when no/invalid/expired/revoked session. |
| POST | `/platform/auth/logout` | Revokes the current session and clears both cookies. CSRF required. |

- **Cookie:** `sigma_session`, opaque random id, `HttpOnly`, `SameSite=Lax` (configurable to
  `Strict`), `Secure` on by default and configurable off (`SIGMA_SESSION_COOKIE_SECURE`) for plain-HTTP
  local dev only, `Path=/`.
- **Storage:** only the SHA-256 of the session id is stored, so a DB read does not yield a usable
  cookie. Table `auth_sessions`: `id`, `token_hash` (unique), `csrf_hash`, `user_id` → `users.id`,
  `created_at`, `expires_at`, `last_used_at`, `revoked_at`.
- **Revocation:** logout sets `revoked_at`; the next request with that cookie is 401. Expiry is
  absolute (`SIGMA_SESSION_MINUTES`, default 480, same as the legacy JWT lifetime).
- **Active re-check:** every session request reloads the user; a disabled account gets 403
  `Account is disabled`, same as the bearer path.
- **CSRF:** synchronizer token bound to the session (hash stored in `auth_sessions.csrf_hash`), also
  mirrored in a non-HttpOnly `sigma_csrf` cookie so the SPA can read it after reload. Every
  state-changing request (POST/PUT/PATCH/DELETE) authenticated by the session cookie must send
  `X-CSRF-Token` equal to that token; otherwise 403. Safe methods are not checked. Requests that
  carry `Authorization` or `X-Viper-Token` are authenticated by those credentials, not the cookie,
  so they are not subject to CSRF (a cross-site page cannot set those headers).
- **Legacy routes accept the cookie too**, so the new cookie-only shell can call existing read/write
  endpoints. Precedence: an `Authorization` header, when present, decides exactly as today; the
  cookie is consulted only when there is no `Authorization` header. Bearer behavior is unchanged.
- **Temp-password gate** is kept: a session for a user with `must_change_password` gets the same
  403 `PASSWORD_CHANGE_REQUIRED` marker on gated routes; `/auth/me` and `/auth/change-password`
  stay reachable.
- **Login rate limit:** the session login shares the existing per-client limiter
  (`backend/app/ratelimit.py`, 5 attempts / 60 s) → 429.
- Bad credentials → 401 `Invalid username or password`, same message as legacy (no account enumeration).

### Where the code goes

ROADMAP proposes `backend/app/auth/` as a package, but `backend/app/auth.py` already exists and a
package of the same name would shadow it. Session code lives in `backend/app/platform/`
(`sessions.py`, `routes.py`) and the model is added to `backend/app/models.py` so
`Base.metadata.create_all` creates it. `auth.py` only gains optional parameters and a cookie
fallback; `require_viper` is not modified.

### Tests (written first)

- Login sets an HttpOnly cookie, returns no token, wrong password 401, disabled account 401.
- Cookie authenticates `/platform/auth/session` and a legacy read route; tampered/unknown cookie 401.
- Logout revokes: replaying the old cookie → 401.
- Expired session → 401. Disabled-after-login user → 403.
- CSRF: cookie-authenticated POST/PATCH without or with a wrong `X-CSRF-Token` → 403; with the right
  token → succeeds. Bearer-authenticated writes unaffected.
- Legacy `/auth/login` still returns `access_token` and bearer calls still work.
- Rate limit trips on the 6th session-login attempt.
- Cookie flags: HttpOnly, SameSite, Secure (default and configurable).

### For Donatello

- **New table `auth_sessions`** (see Storage above). No Alembic migration is written here; the
  Alembic baseline/next revision must include it. On SQLite, `init_db()` → `create_all` creates it.
- New settings (env, optional): `SIGMA_SESSION_COOKIE_SECURE` (default true),
  `SIGMA_SESSION_COOKIE_SAMESITE` (default `lax`), `SIGMA_SESSION_MINUTES` (default 480).
- The reverse proxy must serve SPA and API on one origin for the `SameSite=Lax` cookie.
- Expiry reaping of old `auth_sessions` rows is a later job (ADR 0003 consequences); expired rows are
  rejected on read meanwhile.

## Out of scope

Frontend changes, Alembic migrations, Postgres wiring, CI, ROADMAP/WISHLIST/design files, deploy,
any real data. Legacy→platform role mapping (ROADMAP W1 scope item 5) is not in this pass.
Generic not-found for unauthorized objects (ADR 0003 decision 6) applies to platform object routes,
which arrive in later waves.
