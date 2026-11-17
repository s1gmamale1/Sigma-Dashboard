# How checkpoints are verified

Work proceeds in small, bounded checkpoints. Each one stops for review before the next begins.

1. **Contract first.** Each checkpoint has a written scope and acceptance criteria before any code is written.
2. **Test-driven.** New behavior gets tests that fail on the pre-change code and pass after (RED → GREEN). The pre-change source is frozen so the failure can be replayed.
3. **Full gates.** Backend tests run against a disposable PostgreSQL database. The frontend runs its unit and component tests, type checks, lint and production build. Source-diff manifests prove what changed.
4. **Independent review.** A separate reviewer re-runs checks and adds adversarial probes. Findings are classed Critical, Important or Minor, and any Important finding blocks acceptance.
5. **Correction rounds.** Fixes come with new regression tests. Earlier failing evidence and review reports are kept unchanged as history.
6. **Bounded acceptance.** The owner side accepts only the exact reviewed checkpoint, never "the product". Mocked or harness evidence is labelled as mocked.

## What this does not yet cover

- Real signed-in end-to-end proof against a real app and database has not been done for the platform UI yet.
- No staging environment, migration rehearsal, restore drill, load test or security release review has run yet.
- Passing test suites are not a progress or readiness measure on their own.

Detailed receipts, review reports and raw evidence are kept privately and are not part of this public repository.
