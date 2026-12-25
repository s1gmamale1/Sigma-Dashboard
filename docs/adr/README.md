# Architecture Decision Records

Decisions that shape the Sigma Dashboard rebuild, in the order they were taken. Each ADR records the
context it was decided in, the decision, what else was considered, and what it costs — so a later
reader can tell whether the reasoning still holds.

**Everything indexed here is Spec-only.** An ADR records a decision, not an implementation. See
[ROADMAP.md](../../ROADMAP.md) for which wave implements what, and
[WISHLIST.md](../../WISHLIST.md) for captured items not yet scoped into a wave.

## Index

| # | Title | Status | Date | Affects |
|---|---|---|---|---|
| [0001](0001-keep-fastapi-react.md) | Keep FastAPI + React for the rebuild | Proposed (Wave 0) | 2026-12-25 | W1, W5 |
| [0002](0002-postgresql-alembic.md) | PostgreSQL + Alembic for platform, sessions and jobs | **Proposed — consolidation sub-decision pending Leo** | 2026-12-25 | W1, W2, W9 |
| [0003](0003-server-side-sessions-csrf-cookie-auth.md) | Server-side sessions, CSRF and cookie auth for browsers; `X-Viper-Token` allowlisted to legacy endpoints | Proposed | 2026-12-25 | W1, W3, W4, W8 |
| [0004](0004-legacy-untouched-until-cutover.md) | Legacy app stays untouched until cutover; single-writer cutover with rollback | Proposed | 2026-12-25 | W1–W9 |
| [0005](0005-github-app-at-w7.md) | Use the owner's already-registered GitHub App at W7, read-only | **Accepted (owner fact)** for the registration; integration design Proposed | 2026-12-25 | W4, W7, W8 |

## Decisions still open for Leo

These are tracked in **Open decisions for Leo** in [ROADMAP.md](../../ROADMAP.md). The two that an
ADR is waiting on:

- **Storage consolidation vs SQLite adapter** — the open sub-decision inside ADR 0002. W2 cannot be
  planned in detail until it is answered.
- **Redesign depth** — direction B is the default W1 target; Leo may override to A at the W0 PR
  (token swap in W1). ADR 0001 fixes the stack, not the visual direction.

## How to add an ADR

1. **Numbering is append-only.** Take the next unused number, zero-padded to four digits. Numbers are
   never reused, even if an ADR is later rejected or superseded.
2. **File name:** `NNNN-kebab-case-title.md` in this directory.
3. **Use the section order below.** Reviewers rely on it.
4. **Add a row to the index table above**, in number order, with the status and the waves it affects.
5. **One decision per ADR.** If a decision has an unresolved sub-decision, say so in the Status line
   and name who owns it, as ADR 0002 does.
6. **Cite evidence.** Any claim about existing code or docs carries a `path:line` reference that was
   actually read — see the "Evidence paths used in this file" section in
   [ROADMAP.md](../../ROADMAP.md) for what those paths mean.
7. **No secrets, live IDs or real member data.** This repository is public. Refer to secrets by name.

### Superseding — never edit history

An ADR's Context, Decision and Alternatives are a record of what was known and chosen at a point in
time. When a decision changes:

- Write a **new** ADR that states what it supersedes.
- Set the old ADR's Status to `Superseded by NNNN` and add a link. Change nothing else in it — not
  the context, not the reasoning, not the consequences, even if they now read as wrong.
- Update the index row's status.

The same applies to a decision that is withdrawn: mark it `Rejected` or `Withdrawn` with a pointer to
why, and leave the body intact.

### Section order

```
# ADR NNNN — Title

- **Status:** Proposed | Accepted | Rejected | Superseded by NNNN
- **Date:** YYYY-MM-DD
- **Deciders:** who decides, who authored, who is affected
- **Product-truth:** Built | Mocked | Spec-only

## Context
## Decision
## Alternatives considered
## Consequences
   (positive and negative, both stated)
## Follow-ups
```
