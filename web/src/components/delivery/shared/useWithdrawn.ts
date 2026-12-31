/**
 * Clear a selection whose authority the server has taken back.
 *
 * Every delivery write surface holds a **selection** — a milestone `editingId`,
 * the task a board or a queue is deciding on, the revision a decision dialog is
 * open on, a scope `intent`, the create flag behind a "New …" dialog — and draws
 * its dialog from that selection *plus* the live `allowed_actions` behind it
 * (`isActionLive`). The second half is what closes the dialog when a refetch
 * withdraws the action, and the surfaces all do that correctly.
 *
 * What they did not all do was clear the selection. Hiding the dialog is the
 * render; the state is still pointing at a write the server has refused to
 * offer, so the *next* refetch to answer with the action back — a retried read,
 * a tab return, the refetch a 503's own retry sets off — silently puts the
 * dialog back on screen, mid-session, for an action nobody re-asked for. Worse,
 * it comes back seeded: the draft it holds, the note being typed, the decision
 * it was about. A confirmation that appears on its own is the same defect as one
 * that stays after its button has gone.
 *
 * So the rule is one line per selection, next to `useCloseWhenReadOnly` (which
 * is this same rule for the compact shell): when the authority behind a held
 * selection goes, the selection goes with it.
 *
 * ## What `offered` means
 *
 * "There is nothing selected, **or** the read behind the selection has not
 * answered yet, **or** the server still offers the action." The absence has to
 * be in the predicate rather than in the caller, because an absent selection is
 * not a withdrawal and must not fire the clear — `documents` wrote it as
 * `dialog === null || isActionLive(…)` and that is the shape every caller uses.
 *
 * The middle term is the one that is easy to leave out, and leaving it out is a
 * second bug rather than a safe default: every authority on these screens is
 * read off a query's `data`, and a read that has not answered has no
 * `allowed_actions` at all — so `isActionLive(undefined)` is `false` for a
 * *loading* read exactly as it is for a withdrawn action. Two pinned contracts
 * caught it. Walking a task record from 301 to 302 with a Reopen dialog open is
 * one component taking a new prop, and while 302's read is out there is no
 * `task.accept` to be live: clearing there closed a dialog the route change was
 * specified to keep (`w6-identity-review1`, finding 2), and the same step
 * between two projects' milestones closed the create dialog G7 pins. So
 * "withdrawn" means *the read answered and the action is not in it* — and a read
 * whose answer never comes leaves the selection where it is, which costs
 * nothing: the dialog is not drawn in that window either.
 *
 * ## "Answered" is not `data !== undefined`
 *
 * That middle term was written as `query.data === undefined`, and an absent
 * `data` is **two** facts rather than one. A read the server *refused* —
 * 403/404 over the object, or a session-wide 401 — buries every cached record in
 * its scope and withholds `data` from the page exactly as a read in flight does
 * (`useScopedQuery`). So the loading term was also catching the refusal, and a
 * refusal is the strongest withdrawal there is: the records are off the screen,
 * replaced by the generic not-found or the area's own refusal sentence. The
 * selection behind them stayed, so the next read to answer authorized — the
 * retry the unavailable state offers, a tab return, the refetch a failed write
 * sets off — put the dialog back on screen, seeded, over records the visitor had
 * been told they may not see. That is the same defect as the withdrawal this
 * file is about, arriving by the other door.
 *
 * `readAnswered` is that middle term, named once so no surface states it as the
 * loading check alone. It reads `concealed` rather than `denied` on purpose:
 * `denied` is "the refusal is the server's *latest* word", which a following 503
 * or dropped connection takes away, while `concealed` is the burial itself and
 * outlives it. The records stay buried either way, so the withdrawal stands.
 *
 * What it still does not catch is an ordinary failure — a 5xx, a timeout, a
 * dead socket. Nothing was refused there and nothing was buried: the screen says
 * "unavailable right now" beside a Retry, the server has withdrawn nothing, and
 * the read that answers next is the same read answering late. A selection held
 * across that is the person's own, so it stays.
 *
 * ## Why this does not lose the failure
 *
 * A write hook reads an absent `identity.key` member as *unchanged*
 * (`resolveTarget`), on purpose: closing a dialog is not navigating to another
 * record, and a refusal can withdraw the very action it refused. Clearing a
 * selection therefore moves the key member from the row to `null`, which is the
 * same generation — so the outstanding outcome, its name and its ordinal all
 * survive, and the surface's own `WriteNoticeList` (excluded only while the
 * dialog is *drawn*) keeps showing it. That is the whole reason this is a clear
 * of the selection and not a `reset()`.
 */
import { useEffect, useRef } from "react";

/**
 * Has the read behind a selection *answered* — with records, or with a refusal?
 *
 * The middle term of every `offered` predicate below. See "Answered is not
 * `data !== undefined`" above: a concealed read withholds `data` like a read in
 * flight, and treating the two alike is what let a refused project put a seeded
 * dialog back on screen the moment the next read answered authorized.
 *
 * Takes the query object rather than its `data`, because `concealed` is the half
 * a destructured `data` leaves behind.
 *
 * @param read Any delivery or W3 read — `useDeliveryQuery`, `useScopedQuery`.
 */
export function readAnswered(read: { data: unknown; concealed?: boolean }): boolean {
  return read.data !== undefined || read.concealed === true;
}

/**
 * @param offered Nothing is selected, the read behind the selection has not
 *   answered, or the action is still live. `false` is a withdrawal, and only a
 *   withdrawal.
 * @param clear Drop the selection. Read through a ref so an inline arrow at the
 *   call site does not re-run this on every render — the same contract
 *   `useCloseWhenReadOnly` has.
 */
export function useClearWhenWithdrawn(offered: boolean, clear: () => void): void {
  const clearRef = useRef(clear);
  clearRef.current = clear;
  useEffect(() => {
    if (!offered) clearRef.current();
  }, [offered]);
}
