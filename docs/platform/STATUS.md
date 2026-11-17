# Platform redesign — current status

**As of 2026-11-17.** This is the public summary of the delivery-platform redesign for Sigma Dashboard. It is documentation only.

## Headline

- **The new platform is not on `main` and is not deployed.** `main` (and the running Dashboard) is still the existing legacy Dashboard. This branch adds documentation only. It contains no platform code.
- All platform code so far exists **only in a private, uncommitted local development workspace**. Reviewers have checked it there in bounded checkpoints. Nothing in it has been released.
- **Implementation is paused** by the owner. This documentation update does not resume it.
- **There is no measured overall completion percentage.** An earlier informal "about 35–45 %" figure was a rough, subjective build estimate against the original plan. It was not measured progress, an acceptance rate or production readiness, and it is withdrawn. Test counts, elapsed time and commit counts are not used as progress.

## Legend

- **Build state:** *Built* = code plus automated tests exist in local development. *Mocked* = shown only in a mocked harness or static prototype. *Spec-only* = designed on paper, no code.
- **Review state:** *Accepted* = a bounded checkpoint passed independent review and owner-side acceptance. It never means the whole product is accepted. *Needs correction* = the latest independent review asked for changes. *Unreviewed* = no completed independent verdict. *Not started*.

## Capability status

| Area | Build | Review | Notes |
|---|---|---|---|
| Tooling baseline (lint, type checks, OpenAPI regeneration) | Built | Accepted (bounded) | Local only |
| Legacy login token revocation | Built | Accepted (bounded) | Not deployed; legacy Dashboard unchanged |
| Platform server-side sessions, CSRF protection, login rate limiting | Built | Accepted (bounded) | PostgreSQL-backed |
| Cookie-only browser authentication | Built | Accepted (bounded) | No tokens in browser storage |
| Data model, authorization, identity, retained attendance-module boundary | Built | Accepted (bounded) | Some carried concurrency/fencing items remain open |
| Delivery workflow backend: scope, work, acceptance, progress | Built | Accepted (bounded) | — |
| Milestones, project lifecycle, task disposition, completion policy | Built | Accepted (bounded) | — |
| Read API for the UI (people, project lead, task summaries) | Built | Accepted (bounded) | — |
| Platform UI cut: shell, portfolio, project overview and progress, task list and detail, creating/editing backlog tasks, drafts and conflicts | Built | Accepted (bounded functional checkpoint) | Not the full UI acceptance set |
| Visual design matching the existing Dashboard style (static design comps) | Mocked | Accepted (design checkpoint) | Prototype, not application |
| React reskin to the Dashboard visual style | Built | Accepted (bounded) | Presentation only; verified in a mocked harness |
| Real signed-in end-to-end UI proof (desktop + mobile, real app + database) | — | Not started (held) | Required before any UI release |
| Configurable project icons | Built | **Needs correction** / Unreviewed | Image upload validation still has a structural gap; final UI re-review was interrupted by the pause |
| Remaining UI: board, status moves, review/accept dialogs, scope editor, milestone commands, members/admin/settings, attendance and history screens | Spec-only | Not started | Some backend APIs exist |
| Immutable document revisions and approvals (P3) | Spec-only | Not started | — |
| GitHub App integration: repository inventory, PR/review/CI evidence (P4) | Spec-only | Not started | Needs an owner-approved GitHub grant. UI shows "Not connected" |
| GitHub commits/PRs/recent-activity view (owner request) | Spec-only | Not started | Depends on P4 |
| Authenticated API/MCP editing of milestones and document uploads (owner request) | Spec-only | Not started | Depends on scoped service clients and P3 |
| Automatic milestone/progress/readiness tracking (owner request) | Spec-only | Not started | Evidence may update criteria; business acceptance stays a human decision unless separately approved |
| Staging, data-preserving migration, restore drill, pilot and release decision (P5) | Spec-only | Not started | Hosting and budget decisions still open |

Unweighted count of these 20 rows: 11 accepted bounded checkpoints (one design-only), 1 needing correction, 8 not started. This is an inventory, not a percentage.

## Where things are

| Place | Platform content |
|---|---|
| GitHub `main` | None. Legacy Dashboard only |
| This docs branch | Status and design documentation only (`docs/platform/`), no code |
| Running Dashboard | Legacy Dashboard only. Platform not deployed |
| Private local development workspace | All platform code, tests and detailed review evidence. Uncommitted |

## Next bounded steps (not started; each needs an explicit owner go-ahead)

1. Project icons, correction round 2: close the image-validation gap and complete the interrupted UI re-review.
2. Real signed-in end-to-end UI proof on an isolated environment.
3. Remaining UI, then document custody (P3), GitHub integration (P4, needs owner grant), the owner-requested automation features, then staging and release (P5).
4. A separate owner decision on when and how the local platform code is committed, reviewed and published.

See [ROADMAP.md](ROADMAP.md) for phases and [VERIFICATION.md](VERIFICATION.md) for how checkpoints are verified.
