# API, GitHub evidence and automation boundaries

*Mostly planned design. See [STATUS.md](STATUS.md) for what exists.*

## Platform API (`/api/v1/platform`)

- **Built locally (not released):** session auth, projects, people lookup, milestones, tasks, scope, acceptance, progress, lifecycle commands and project icons. The project-icon endpoints still need a correction.
- Conventions: cookie sessions with CSRF, optimistic versions (`If-Match`, stale → 412), idempotency keys for safe retries, structured error codes, and generic not-found for unauthorized objects.
- The OpenAPI schema is generated from the code and checked in tests.

## GitHub integration (planned, P4)

- A GitHub App with read-only permissions on owner-selected repositories only. No installation or grant has been made.
- Ingested evidence covers repository inventory, pull requests, reviews, check runs and releases. Webhooks are verified, de-duplicated and reconciled by periodic full syncs.
- Evidence is linked to tasks but **never accepts work by itself**. Merge, review, release and deployment are shown as separate badges.
- No commit, line-of-code or activity leaderboards, and no automatic employee evaluation.

## API/MCP clients (planned, owner request)

- Scoped service clients for editing milestones and uploading documents. They use the same authorization and commands as the UI, with explicit per-project scopes and audit.
- A shared admin secret is never accepted, and no shell-control endpoint exists.

## Automatic tracking (planned, owner request)

- Deterministic webhook and reconciliation evidence can update evidence criteria and readiness indicators automatically.
- Activity, readiness and accepted delivery progress are separate measures. Nobody types a percentage by hand.
- Final business acceptance stays manual unless the owner explicitly enables a separately designed, auditable auto-accept policy.
