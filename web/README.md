# Sigma Dashboard — web client (Vite + React + TypeScript)

The rebuilt Sigma operations UI. Visual direction is **Direction B, "Paper Desk"**
(`design/mockups/b/`): persistent left sidebar on desktop, a focus-trapping
drawer at narrow widths, dense 14/20 type, flat record surfaces, and light/dark
driven by one `data-theme` attribute on `<html>`.

This app is new and runs alongside the legacy app; **the legacy deployment on
`:8001` is left untouched (ADR 0004)**. Nothing here reads or writes it.

---

## Prerequisites

| Need | Version | Used for |
| --- | --- | --- |
| Node.js | 20 or newer | Vite 6, Vitest 3 |
| npm | 10+ (ships with Node 20) | install / scripts |
| Google Chrome | any current build at `/usr/bin/google-chrome` | `npm run check:contrast` only |

The platform API is optional for UI work: with no backend running the app still
renders (auth falls back to its mocked state) and the contrast gate still
passes, because the expected `/api/v1/platform/auth/session` failure is filtered out
of the error assertions.

## Install

```bash
cd web
npm install
```

## Run

```bash
# Dev server with HMR — http://127.0.0.1:5174   (NOT :8001, which is the legacy app)
npm run dev

# Production build, then serve the build — http://127.0.0.1:4174
npm run build && npm run preview
```

Both servers bind `0.0.0.0` so a remote box can be reached over the network;
use the `127.0.0.1` URLs above locally.

## How `/api` is proxied

The client never hardcodes an API host. Every request goes to a **same-origin**
`/api/...` path, and the dev and preview servers forward that prefix to the
platform API:

```
browser → http://127.0.0.1:5174/api/v1/...   (dev)
          http://127.0.0.1:4174/api/v1/...   (preview)
              └─ vite proxy ─→ $VITE_API_TARGET/api/v1/...
```

- Default target: `http://127.0.0.1:8002` (`vite.config.ts`).
- Override per run: `VITE_API_TARGET=http://127.0.0.1:9000 npm run dev`.
- `changeOrigin` is **off**, so the API sees the original `Host` header and
  cookie/CSRF handling behaves exactly as it will behind the production
  same-origin reverse proxy.
- In production there is no Vite proxy: the reverse proxy serves the built
  assets and `/api` from one origin, which is what keeps session cookies
  first-party.
- Legacy `:8001` is never a target. Per ADR 0004 it stays live and unmodified
  until cutover.

## Verification

Run all four from `web/`:

```bash
npm run typecheck     # tsc --noEmit
npm run lint          # eslint src scripts
npm test              # vitest run (jsdom; a11y behaviour of the mobile menu)
npm run check:contrast # real Chrome: axe color-contrast + overflow + scroll
```

`check:contrast` drives a real browser (`playwright-core` against the system
Chrome at `/usr/bin/google-chrome`, with `axe-core` injected into each page)
over `/`, `/projects`, `/projects/demo`, `/reviews`, `/team`, `/admin` and
`/login` at **1440x900** and **390x844**, in **light and dark**, plus `/` at
390x844 in both themes with the mobile menu open. The theme is set through
`localStorage["sigma-ui-theme"]` before navigation and then verified against
`documentElement[data-theme]`, so a case can never silently test the wrong
theme. For each case it asserts:

- zero axe `color-contrast` violations (WCAG AA),
- `documentElement.scrollWidth <= clientWidth` (no horizontal overflow),
- at 390x844, a clean scroll to the bottom (`scrollHeight >= clientHeight`),
- zero `console.error` and zero uncaught page errors — the expected
  `/api/v1/platform/auth/session` 404 / connection refusal with no backend running is
  filtered out by name; real JS and React errors are not.

It writes `<out>/contrast-report.json` plus
`<out>/screenshots/b-<route>-<W>x<H>-<theme>.png` (and
`b-home-390x844-<theme>-menu-open.png`), defaulting `<out>` to `web/qa-out`
(gitignored; override with `--out` or `SIGMA_VISUAL_OUT`). It exits **1** on any contrast violation,
horizontal overflow, scroll failure, console error or page error — **0** when
clean.

```bash
# Against an already running server instead of auto-spawning vite preview:
node scripts/contrast-check.mjs --url http://127.0.0.1:4174 --out ./qa-out
```

With no `--url` the script spawns `npx vite preview --host 127.0.0.1 --port 4175`
from `web/` itself and kills it on exit, so run `npm run build` first.

## Built vs Mocked — Wave 1

| Area | Status | Notes |
| --- | --- | --- |
| Vite + React + TS scaffold, `/api` proxy, typecheck/lint/test wiring | **Built** | `vite.config.ts`, `eslint.config.js`, `tsconfig.json` |
| Direction B tokens + app shell CSS (sidebar, top bar, records) | **Built** | ported from `design/mockups/b/` by the `wave1/fe-shell` slot; the drawer consumes those semantic roles (`--surface`, `--ink`, `--secondary`, `--divider`, `--selected`, `--action`, `--focus`, `--e-2`) and adds no colours of its own |
| Mobile navigation drawer (`src/app/MobileMenu.tsx`, `src/app/mobile-menu.css`) | **Built** | focus move-in, Tab/Shift+Tab trap, Escape/backdrop/link close, focus return; `role="dialog" aria-modal="true"`; drawer scrolls itself and never locks `body` overflow (QA gate #5) |
| Rendered contrast + overflow gate (`scripts/contrast-check.mjs`) | **Built** | axe-core in real Chrome, 7 routes x 2 viewports x 2 themes + menu-open |
| Unit tests for the drawer (`src/test/mobile-menu.test.tsx`) | **Built** | Vitest + Testing Library, 11 cases |
| Login screen, cookie session & CSRF wrapper (`src/lib/api.ts`, `src/lib/auth.tsx`, `src/routes/LoginPage.tsx`) | **Built** | wired to real `POST /api/v1/platform/auth/login`, `GET /api/v1/platform/auth/session`, `POST /api/v1/platform/auth/logout` with `sigma_session` + `sigma_csrf` cookies, `X-CSRF-Token` header, and `{data, meta, error}` envelope; dev preview fallback is visibly tagged `MOCKED` only when backend is unreachable |
| Projects / reviews / team / admin page data | **Mocked** | honest empty states with zero invented rows, labelled on screen with a `MOCKED` badge |
| Attendance, progress and acceptance figures | **Mocked** | never inferred — no real numbers are displayed anywhere yet |
| Route guard (`src/app/RequireSession.tsx`, `src/lib/redirect.ts`) | **Built** | every app route except `/login` waits for `GET /session` (neutral loading state), redirects signed-out visitors to `/login?next=<path>` with `replace`, and returns to `next` after login only when it is a same-origin relative path; `/login` while signed in goes to `/`; logout clears the TanStack Query cache and replaces to `/login` |
| Admin role gating | **Built** | `GET /session` returns `role`; the Admin link (account menu and mobile drawer) and the `/admin` route are limited to `role === "admin"`. Server-side enforcement stays with the backend lane |
| Viper endpoints (`X-Viper-Token`, `{data, meta, error}`) | **Spec-only** | backend lane owns the contract; the client does not call them yet |

Any screen showing mocked data renders a visible `MOCKED` badge, so a
screenshot can never be mistaken for real operations data. The drawer shows one
too when it is handed `isMocked`.

**Local HTTP backend startup (same-origin cookie dev):**
```bash
SIGMA_SESSION_COOKIE_SECURE=false SIGMA_JWT_SECRET=dev-secret-change-me-16chars SIGMA_VIPER_TOKEN=dev-viper-token-16chars \
  PYTHONPATH=backend uvicorn app.main:app --host 127.0.0.1 --port 8002
```
Then start the SPA with `VITE_API_TARGET=http://127.0.0.1:8002 npm run dev` (or `npm run preview`). Vite proxies `/api/*` on the same origin so `SameSite=Lax` cookies (`sigma_session` HttpOnly, `sigma_csrf` readable) flow cleanly while legacy `:8001` stays untouched.

## Route guard

- Signed out on `/`, `/projects`, `/projects/:projectId`, `/reviews`, `/team`, `/admin` (or any unknown path) → `/login?next=<path>` (`/` omits `next`).
- After a successful login, the app goes to `next` only if it starts with a single `/`, is not `//…` or `/\…`, has no backslash or control characters, and resolves to this origin. Otherwise it goes to `/`.
- `/login` while signed in → `/`. Logout → `/login` (replace) and `queryClient.clear()`.
- The dev-only MOCKED preview sign-in works only when the backend is unreachable or `VITE_MOCK_AUTH=true`, and always shows the MOCKED badge. The preview user is a viewer, so it does not see Admin.

## Contrast check with the route guard

Guarded routes need a session, so `npm run check:contrast` signs in first with a synthetic seeded user on the local backend, passed through the environment (never committed):

```bash
SIGMA_E2E_USER=<synthetic user> SIGMA_E2E_PASSWORD=<synthetic password> \
  npm run check:contrast -- --url http://127.0.0.1:4174 --out ./qa-out
```

The `/login` cases run signed out. Each case fails if the browser ends on a different path than the route under test.
