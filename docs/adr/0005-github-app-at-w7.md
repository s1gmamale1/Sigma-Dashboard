# ADR 0005 — Use the owner's already-registered GitHub App at W7, read-only

- **Status:** **Accepted (owner fact)** for the registration itself; the **integration design is
  Proposed**
- **Date:** 2026-12-25
- **Deciders:** Leo (owner — the registration is his, and the decision to connect at W7 is his) ·
  Jorvis (coordinator) · Leonardo (backend lane, author, owns the evidence API) · Donatello (systems
  lane, App client, webhooks, sync jobs) · Michelangelo (frontend lane, Activity tab) · Raphael (gate)
- **Product-truth:** Spec-only

## Context

The Nov 17 2026 plan treated GitHub integration as P4, read-only, on owner-selected repositories,
and recorded that "no installation or grant has been made"
(`docs/platform/API-AND-AUTOMATION.md:13`), with the phase blocked on an owner GitHub grant
(`docs/platform/ROADMAP.md:11`, `docs/platform/STATUS.md:36`).

On Dec 25 2026 Leo stated that he **already has a GitHub App registered**. That changes the status of
one thing only: the registration is no longer an open decision. What remains is integration design
and the mechanics of pointing an existing App at a test environment.

The per-project GitHub activity view is a separate owner request that depends on this phase
(`docs/platform/STATUS.md:37`) and carries no size estimate (`docs/platform/ROADMAP.md:18`, `:22`).

This repository is public. Nothing about App credentials can live in it.

## Decision

### Accepted (owner fact)

1. **The App exists and is Leo's.** Registering a GitHub App is not an open decision and does not
   need to be re-litigated in a later wave.

### Proposed (integration design, W7)

2. **Connect at W7, not earlier.** The project↔repository link is reserved in W4 so that connecting
   later needs no data migration.
3. **Read-only permissions**, on owner-selected repositories only
   (`docs/platform/API-AND-AUTOMATION.md:13`). No write scope is requested, for any convenience.
4. **Repoint the App's callback and webhook URLs — and its IP allowlist, if one is set — at the test
   environment first**, then connect. Any change to a production URL is confirmed with Leo before it
   is made.
5. **Credentials are pulled from the vault by name at W7**, never before and never into this repo:
   **App ID**, **private key**, **webhook secret**, **client ID**, **client secret**. They are
   referred to by name in all documents, including this one. No value, fingerprint or App ID appears
   in the repository, in commit messages, in fixtures, or in logs.
6. **One repository maps to one project, keyed on the provider's immutable ID**, not the repository
   name (`docs/platform/ARCHITECTURE.md:19`). Renames and transfers must not orphan evidence.
7. **A merged PR is not an accepted task**, and a release is not a deployment
   (`docs/platform/ARCHITECTURE.md:17`). Evidence is linked to tasks but never accepts work by itself;
   merge, review, release and deployment are shown as separate badges
   (`docs/platform/API-AND-AUTOMATION.md:15`). Business acceptance stays human
   (`docs/platform/API-AND-AUTOMATION.md:27`).
8. **Webhooks are signature-verified and de-duplicated by delivery id**, and reconciled by periodic
   full syncs so a dropped delivery self-heals
   (`docs/platform/API-AND-AUTOMATION.md:14`).
9. **No leaderboards and no automatic employee evaluation** — no commit counts, no lines of code, no
   activity rankings (`docs/platform/API-AND-AUTOMATION.md:16`). This matters here specifically
   because the same product already holds attendance and performance data
   (`backend/app/models.py:170-196`); GitHub evidence must not become an input to it.
10. **Unconnected projects display "Not connected"** rather than empty or fabricated state
    (`docs/platform/ARCHITECTURE.md:31`).

## Alternatives considered

- **Register a new App for the rebuild.** Rejected: Leo's App already exists, and a second
  registration would double the credential surface for no benefit. Revisit only if the existing App's
  permissions cannot be narrowed to read-only.
- **Connect in W1 so evidence is available early.** Rejected: there is no project model to attach
  evidence to until W4, and connecting early means live credentials in play across six waves of
  churn.
- **Point the App at production directly.** Rejected: the first connection is also the first test of
  signature verification, de-duplication and reconciliation. Test environment first.
- **Use a personal access token instead of an App.** Rejected: a PAT is a user-scoped shared secret
  with no per-repository installation boundary, and it is exactly the shared-secret pattern W8
  retires (`docs/platform/API-AND-AUTOMATION.md:20-21`).
- **Let CI or merge status auto-accept tasks.** Rejected: it contradicts the product's central
  authority rule (`docs/platform/ARCHITECTURE.md:17-18`). Auto-acceptance is possible only under a
  separately designed, auditable, owner-approved policy
  (`docs/platform/API-AND-AUTOMATION.md:27`), which is not this ADR.
- **Poll the API instead of receiving webhooks.** Rejected as the primary mechanism (rate limits,
  latency), retained as the reconciliation mechanism.

## Consequences

**Positive**

- W7 starts without waiting on App registration. Installing the App on, or granting it, the
  repositories is still confirmed at W7.
- Read-only scope bounds the worst case: the integration can be wrong, but it cannot change anything
  on GitHub.
- Immutable-provider-ID keying makes renames and transfers non-events.
- Verified, de-duplicated webhooks plus reconciliation mean evidence is trustworthy enough to show,
  while the authority rule means it is never trusted enough to accept.

**Negative**

- Repointing a live App's callback and webhook URLs can disturb whatever that App is currently
  attached to — hence Leo's confirmation before any production URL change.
- Five credentials must exist in the vault and be retrievable by name at W7; if the private key is
  unavailable or unrotatable, W7 stalls.
- Webhook receipt means a publicly reachable endpoint in the test environment, with signature
  verification as the only gate — it must be right on the first try.
- Evidence badges invite the misreading "the PR is merged, so the task is done"; the UI has to carry
  that distinction explicitly, which is design work in W7.
- An IP allowlist on the App, if one is set, constrains where the test environment can be hosted —
  which interacts with **open decision 1** (hosting and budget).

## Follow-ups

- **Leo:** confirm the repointing of callback/webhook URLs to the test environment before W7
  executes it; confirm whether an IP allowlist is in force.
- W4 (Leonardo): reserve the project↔repository link keyed on the immutable provider ID.
- W7 (Donatello): App client, webhook receiver with signature verification and delivery-id
  de-duplication, reconciliation sync job on the job table; vault-by-name credential retrieval.
- W7 (Leonardo): read-only evidence API, scoped to owner-selected repositories; a test asserting
  evidence cannot transition a task to accepted.
- W7 (Michelangelo): Activity tab with separate badges for merge, review, release and deployment;
  "Not connected" state.
- W7 (Raphael): gate check that no write scope is requested and no credential value appears anywhere
  in the repository.
- W8: scoped service clients, which are the forward path away from shared secrets generally
  (`docs/platform/API-AND-AUTOMATION.md:20-21`).
