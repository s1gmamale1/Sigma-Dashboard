# ADR 0004 — The legacy app stays untouched until cutover; single-writer cutover with rollback

- **Status:** Proposed
- **Date:** 2026-12-25
- **Deciders:** Leo (owner, decides cutover) · Jorvis (coordinator) · Leonardo (backend lane,
  author, owns the cutover sequencing contract) · Donatello (systems lane, environments and drills) ·
  Raphael (gate)
- **Product-truth:** Spec-only

## Context

The legacy dashboard is the designated production product (configured to run as a macOS launchd
service labelled `com.sigma.dashboard`, serving uvicorn on port 8001; its Mac host is currently
offline pending hosting decision 1)
(`config/com.sigma.dashboard.plist:7`, `:10-18`), and the same process serves both the
API and the built SPA from one origin (`backend/app/main.py:162-167`,
`docs/API.md:6-7`). On startup it validates runtime secrets, bootstraps the database and
schedules the HR sheet importer (`backend/app/main.py:99-104`).

Five independent writers touch attendance data today:

1. the in-process sheet importer loop, running on a short interval with backoff on consecutive
   failures (`backend/app/main.py:36-57`);
2. the on-demand import endpoint, callable by an edit-capable user **or** the Viper token
   (`backend/app/routes.py:893-906`, `backend/app/auth.py:135-158`);
3. the `/viper/*` upsert endpoints (`backend/app/routes.py:741-817`);
4. the Google Sheet tab import, `POST /google-sheet/import`, callable by an edit-capable user
   (`backend/app/routes.py:867-880`);
5. the chase-state write, `PATCH /attendance/{record_id}/chase-state`, also edit-capable users
   (`backend/app/routes.py:381-402`).

They are not fully serialized with each other: the dashboard-import path bypasses the attendance
import lock and can collide on `uq_attendance_person_shift`
(`WISHLIST.md:134-141`, constraint at `backend/app/models.py:62-66`).

The Nov 17 2026 docs are explicit that nothing of the platform rebuild ever reached `main` or
deployment: `main` and the running dashboard are the legacy app, the platform code lived only in a
private local workspace, and implementation is paused (`docs/platform/STATUS.md:7-9`, `:48-51`). No
staging, migration rehearsal or restore drill has ever run
(`docs/platform/VERIFICATION.md:15`), and release preconditions are all open
(`docs/platform/ROADMAP.md:24-26`).

The tempting shortcut is a hybrid shell: mount new pages inside the legacy app, or proxy legacy
pages into the new shell, so both run against one database during the transition. That is the option
this ADR closes.

## Decision

1. **The legacy app is not modified.** Through W1–W8 no code, config, schema or service change lands
   on it: it stays exactly as it is, configured to serve on port 8001 under launchd
   (`config/com.sigma.dashboard.plist:7`, `:17`). Its SQLite engine configuration stays valid
   (`backend/app/db.py:23-26`) alongside the new PostgreSQL stack (ADR 0002).
   **Unmodified is not the same as running:** its Mac host is currently offline, so whether the
   service is actually up on :8001 during W1–W8 depends on hosting being restored (**open
   decision 1**). Being unmodified holds by construction either way.
2. **No hybrid shell.** The new app is not mounted inside the legacy app, and legacy pages are not
   embedded in the new shell. The two run side by side as separate processes until the switch.
3. **The legacy database is read-only to the rebuild.** Rehearsals work from snapshots; nothing in
   the new stack writes to the legacy database at any point before cutover.
4. **Single-writer cutover.** At the switch, in order: stop the sheet importer and Viper writes,
   capture final changes, reconcile, switch, and ensure **exactly one writer** afterwards. All five
   legacy writers above are enumerated in the runbook, not discovered during the window.
5. **Documented rollback**, including what happens to writes accepted after the switch. A rollback
   that silently drops post-switch writes is not a rollback; the runbook states the disposition.
6. **Cutover stops for Leo.** The switch happens only on an explicit owner go-ahead for that exact
   action, at a window Leo sets (**open decision 7**: timing, downtime, rollback window). Migrations,
   releases and deploys follow the same rule.
7. **Each wave re-verifies that legacy still works.** A check against port 8001 returning the
   unchanged `{data, meta, error}` envelope (`backend/app/main.py:116-122`) is part of
   every wave's definition of done, not a one-off. While the legacy Mac host is offline (**open
   decision 1**) the *live-host* half of that check cannot run: in that state the wave records the
   unmodified-code verification (diff against the deployed revision) and reports the envelope check
   as **blocked on hosting**, never as passed. It is run against a live :8001 from the wave in which
   hosting is restored onward, and it is a precondition of W9.

## Alternatives considered

- **Hybrid shell — mount the new UI inside the legacy app.** Rejected. It puts rebuild code in the
  live process, so every rebuild defect becomes a production incident, and it makes "is the legacy
  app unchanged?" unanswerable. It also forces one database for both, which conflicts with ADR 0002
  whichever way the storage sub-decision goes.
- **Dual-write to legacy and new storage during the transition.** Rejected. It creates two writers
  by design, when the existing writers already collide
  (`WISHLIST.md:134-141`), and reconciliation during dual-write is a moving target.
- **Incrementally refactor the legacy app in place, feature by feature.** Rejected. Leo asked for a
  full redesign including information architecture and routing, which legacy cannot express — its
  tabs are React state, not routes (`frontend/src/App.tsx:125`). Partial refactors would
  also keep the live service in flux for the whole programme.
- **Big-bang cutover with no rehearsal.** Rejected. There has never been a rehearsal or a restore
  drill (`docs/platform/VERIFICATION.md:15`), so the first run must not be the real one.
- **Fix the legacy import-lock collision now, before cutover.** Rejected for this ADR: it would mean
  changing the legacy app. The defect is carried as W2/W9 scope and is resolved in the new storage
  instead (ADR 0002).

## Consequences

**Positive**

- "Is production affected?" has one answer for eight waves: no, by construction.
- Rollback stays cheap for the entire programme — the legacy app remains a complete, unmodified
  fallback, and the rebuild cannot have broken it. Its *availability* as a fallback is a separate
  question: the legacy Mac host is offline, so "roll back and serve from legacy" is only an
  immediately executable plan once hosting is restored (**open decision 1**).
- Rebuild defects cannot reach live data, because nothing in the rebuild can write to it.
- The cutover window is the only risky moment, and it is rehearsed before it happens.

**Negative**

- Two systems run in parallel for most of the programme: two deployments, two sets of credentials to
  keep separate, and duplicated test effort against the legacy contract.
- Users see no benefit until the switch; there is no gradual rollout to hide behind.
- Legacy defects stay live longer than they would under in-place refactoring — including the import
  collision (`WISHLIST.md:134-141`) and the naive-datetime import crash
  (`WISHLIST.md:199-207`).
- The cutover is a single coordinated event, so its window must be scheduled with Leo rather than
  absorbed into a wave.
- Hosting the parallel environment needs **open decision 1** (hosting and budget, since the legacy
  Mac host is currently offline) before W9 — and before any earlier rehearsal that needs a real
  environment.

## Follow-ups

- **Leo:** decisions 1 (hosting and budget) and 7 (cutover timing, downtime, rollback window).
- W1 (all): a per-wave check that the legacy service is unmodified; plus the envelope check against a
  live :8001, which is **blocked while the host is offline** (decision 7 above, open decision 1).
- W2 (Donatello): read-only snapshot procedure; rehearsal on copies only.
- W9 (Leonardo): cutover runbook — writer quiesce order, final capture, reconciliation, switch,
  exactly-one-writer proof, rollback with post-switch write disposition.
- W9 (Donatello): staging, measured migration rehearsal and restore drill.
- W9 (Leo): pilot and the explicit release decision; nothing switches without it.
