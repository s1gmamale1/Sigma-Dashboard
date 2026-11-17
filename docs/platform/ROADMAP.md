# Roadmap

*Status as of 2026-11-17. Implementation is paused, and every next step needs an explicit owner go-ahead. Estimates are the original planning estimates in engineering person-days, not calendar promises or progress measures.*

| Phase | Scope | Original estimate | Status |
|---|---|---:|---|
| P0 | Baseline, security fixes, tooling | 4–6 | Built locally; bounded checkpoints accepted |
| P1 | Data model, authorization, identity, retained attendance boundary | 5–8 | Built locally; accepted after a correction round; some carried items open |
| P2 | Manual projects, tasks, milestones, scope, progress and UI | 7–10 | Backend built and accepted (bounded). UI partly built: core screens and reskin accepted; project icons need correction; real signed-in proof and remaining screens not done |
| P3 | Immutable document revisions, approval, restore, export | 5–8 | Not started |
| P4 | GitHub App: repository inventory and PR/review/CI evidence (read-only) | 6–10 | Not started; needs owner GitHub grant |
| P5 | Staging, data-preserving migration, restore drill, load test, pilot, owner release decision | 5–8 | Not started |
| | **Original MVP total** | **32–50** (+8–13 contingency) | Not complete; nothing released |

## Owner-requested additions (not in the original estimate)

- Configurable project icons in the project menu, cards and heading: built, needs correction.
- GitHub commits, PRs, actors and recent activity per project: not started (needs P4).
- Authenticated API/MCP editing of milestones and document uploads: not started (needs scoped service clients and P3).
- Automatic, evidence-driven milestone/progress/readiness tracking: not started. Business acceptance stays a human decision unless an auditable auto-accept policy is separately designed and approved.

These additions have no size estimate yet, so the original total understates the remaining work.

## Release preconditions (all open)

Real signed-in end-to-end proof, measured restore and migration rehearsal, security and dependency review, performance checks, and an explicit owner release decision. Until then nothing here is production-ready.
