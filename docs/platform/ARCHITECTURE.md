# Architecture and key product rules

*Planned design. Parts are built in private local development (see [STATUS.md](STATUS.md)); nothing is released.*

## Direction

Build a **bounded delivery module on the existing React + FastAPI Dashboard**, not a fork of a full project-management suite. Alternatives considered: OpenProject Community, GitHub Projects, Plane, Huly and Planka. They were rejected as the default for licensing, commercial-gating, maintenance-status or authority-model reasons. OpenProject and GitHub Projects remain fallbacks if maintenance capacity is not funded.

## Storage

- **PostgreSQL** for the new platform domain: workspaces, people, projects, milestones, tasks, scope, acceptance, sessions and background jobs.
- The existing **SQLite attendance/history module is retained** as a single writer behind an authenticated compatibility adapter. It is not ported, and no transaction spans both databases.
- Legacy history is preserved, not rewritten.

## Authority rules

- **Humans own business acceptance.** GitHub supplies read-only evidence (PRs, reviews, CI, releases). A merged PR is not an accepted task, and a release is not a deployment.
- **Progress** = accepted committed scope ÷ committed scope, using fixed leaf-task weights. It is shown with the original baseline, scope changes and reopen history. Nothing is ever marked 100 % until every committed unit is accepted, and there is no free-text percentage field.
- One connected GitHub repository maps to one project. Repository identity is the provider's immutable ID, not its name.
- Roles: company Owner, Admin, project Lead, Contributor, Viewer, plus an infrastructure Operator who cannot accept business work. Self-approval is restricted. Authentication alone grants no write authority.
- New API namespace `/api/v1/platform`. Writes need optimistic versions (stale version → 412) and idempotency keys. The existing legacy endpoints keep their semantics.

## Security baseline

- Revocable server-side sessions in HttpOnly cookies, CSRF protection and login rate limiting. No tokens are kept in browser storage.
- Unauthorized objects return generic not-found; existence is not disclosed.
- Uploads (documents, project icons) are decoded and validated server-side, re-encoded and served only after authorization. Remote URLs are never fetched on a user's behalf.

## UI

The platform UI reuses the existing Dashboard visual language: glass pill top bar, rounded cards, status pills, light and dark themes. It has accessibility support: keyboard paths, visible focus, reduced motion and forced colors. Unbuilt areas are hidden rather than faked. Unconnected GitHub data shows "Not connected".
