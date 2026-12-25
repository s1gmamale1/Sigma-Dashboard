# ADR 0001 — Keep FastAPI + React for the rebuild

- **Status:** Proposed (Wave 0)
- **Date:** 2026-12-25
- **Deciders:** Leo (owner, decides) · Jorvis (coordinator) · Leonardo (backend lane, author) ·
  Donatello (systems lane) · Michelangelo (frontend lane) · Raphael (gate)
- **Product-truth:** Spec-only

## Context

Leo asked for a rebuild of the Sigma Dashboard plus a full redesign of the whole website. Two
things constrain the stack choice.

First, the existing product is already FastAPI + SQLAlchemy 2 + React with Vite and TanStack Query
(`backend/app/main.py:125-169`, `backend/app/db.py:4-26`,
`frontend/src/App.tsx:1-2`, `frontend/package.json:15-18`, `:30-34`), and the
Viper agent depends on its `/api/v1` contract and
`{data, meta, error}` envelope (`backend/app/routes.py:104`,
`backend/app/main.py:116-122`, `docs/API.md:15-29`). A framework change would
mean rewriting that contract surface at the same time as everything else.

Second, the Nov 17 2026 platform analysis already evaluated the alternative of adopting a
project-management suite — OpenProject Community, GitHub Projects, Plane, Huly, Planka — and
rejected them as the default on licensing, commercial-gating, maintenance-status and authority-model
grounds, choosing "a bounded delivery module on the existing React + FastAPI Dashboard"
(`docs/platform/ARCHITECTURE.md:7`).

The redesign Leo asked for is a redesign of structure and visual language, not of the runtime.

## Decision

Keep **FastAPI + SQLAlchemy 2** on the backend and **React** on the frontend.

Frontend stack for the rebuild:

- **Vite** and **TypeScript**.
- **TanStack Router** for real URL routing and **TanStack Query** for server state. Routing is new:
  legacy switches tabs with React state, so no view is linkable
  (`frontend/src/App.tsx:125`).
- **Radix primitives** for accessible dialog, menu, tabs, popover and tooltip behavior.
- **Plain CSS custom-property tokens** in three layers (primitive, semantic, component), light and
  dark. No Tailwind and no shadcn/ui by default.
- **React stays on the legacy major in W1.** Upgrading the major and rebuilding the shell in the same
  wave would make a break impossible to attribute. The upgrade is a separate, later item.

Backend stack: FastAPI, SQLAlchemy 2, Alembic (ADR 0002), background jobs on a DB-backed job table
with leases, retries and de-duplication, and no Redis unless a measured need appears.

## Alternatives considered

- **Adopt a PM suite (OpenProject, GitHub Projects, Plane, Huly, Planka).** Rejected for the reasons
  recorded at `docs/platform/ARCHITECTURE.md:7`; the decisive one is the authority model — this
  product's core rule is that humans accept work and evidence never does (ADR 0005), which these
  tools do not enforce. They remain fallbacks if maintenance capacity is not funded.
- **Rewrite the backend on another framework.** Rejected: it would force a simultaneous rewrite of
  the Viper contract, which is the one interface we have committed to keeping stable through the
  rebuild.
- **Tailwind CSS v4 + shadcn/ui.** Considered seriously and not chosen as the default. The visual
  direction is token-driven with documented contrast substitutions; a utility framework adds a
  second source of truth for the same tokens. Radix gives the accessibility primitives without it.
  Revisit if component velocity becomes the bottleneck.
- **Upgrade React's major version in W1.** Rejected: see above. Not refused, deferred.
- **Keep the legacy frontend and only restyle it.** Rejected: Leo asked for a full redesign, and the
  lack of URL routing (`frontend/src/App.tsx:125`) is structural, not cosmetic.

## Consequences

**Positive**

- No framework migration competes with the redesign for attention or review budget.
- The Viper contract can stay byte-compatible while everything around it changes.
- Existing backend knowledge, tests and the OpenAPI pipeline carry forward.
- Plain CSS tokens keep one source of truth for the design system, which the contrast work depends on.

**Negative**

- Staying on the legacy React major means some current library ergonomics are unavailable in W1, and
  an upgrade wave is owed later.
- Declining Tailwind/shadcn means more hand-written component CSS in W1 and W5.
- Keeping FastAPI means inheriting legacy patterns that must be actively replaced rather than
  abandoned — notably the bearer-JWT dependency tiers (ADR 0003) and `create_all` bootstrapping
  (ADR 0002).

## Follow-ups

- W1: scaffold the frontend with the stack above; record the pinned React major in the wave plan.
- W1: a separate WISHLIST item for the React major upgrade (Donatello owns WISHLIST; append-only).
- W5: revisit the Tailwind/shadcn decision if component delivery is the measured bottleneck.
- Open decision 3 (redesign depth A or B) and open decision 4 (dense-data extension) sit on top of
  this ADR; they change the visual direction, not the stack.
