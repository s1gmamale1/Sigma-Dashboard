/**
 * Re-seed what a surface holds about one record, during the render that first
 * sees another.
 *
 * Every delivery screen is **one mounted component per route pattern**: the
 * workspace shell stays mounted across its five tabs, and `/projects/:projectId`
 * and `/projects/:p/work/:taskId` each have one component behind every id. So
 * walking from project 12 to an already-cached project 13 is a *prop change, not
 * a remount* — nothing unmounts, no `useState` is re-initialised, and every
 * draft, reason, picker choice, page offset and filter the screen was holding
 * about 12 is still there, now sitting on 13's screen above 13's write.
 *
 * That is not a theoretical shape. Raphael's live check walked it: a New
 * milestone draft typed on one project, the dialog left open across the walk,
 * one press — and the milestone was created on the *other* project, read back
 * from the API. The baseline reason dialog carried the same way. The control
 * that showed those two were a real defect rather than a framework-wide one is
 * `ProjectEditDialog`, which re-seeds because its draft is keyed on the project
 * (`usePinnedDraft`'s `identity`): typing into it on 12 and walking to 13 leaves
 * 13's own name and description in the fields, and Save sends 13's values under
 * 13's `If-Match`.
 *
 * This is that keying, for the state `usePinnedDraft` does not hold — a reason
 * textarea, a chosen file, a picked candidate, a filter naming another project's
 * milestone, the page of a list that has gone.
 *
 * ## Re-seeded, not closed
 *
 * The dialog **stays open**. Two pinned contracts require it:
 * `w6-identity-review1` finding 2 keeps a task record's Reopen dialog open
 * across a route change (one component, a prop change — the dialog on screen
 * when 301's answer lands is 302's), and G7 keeps the milestone create dialog
 * open across a sibling-project walk. Closing would also be a worse answer than
 * the defect for anyone who meant to walk: the form they opened disappears. So
 * the record changing re-seeds the form — empty for a create or a reason, the
 * new record's own values for an edit — exactly as opening a fresh one would.
 *
 * ## During the render, never in an effect
 *
 * React's documented "adjust state while rendering". An effect runs *after* the
 * commit, so the old record's draft would be on screen against the new record
 * for a frame — and a press in that frame is the very press this exists to stop.
 * The comparison is held in `useState` rather than in a ref for the half of that
 * rule which is easy to get wrong: React starts renders and throws them away,
 * and a ref written during one it discarded keeps the write, so the surface
 * would believe it had already re-seeded for a record nothing had re-seeded for.
 * Through state the new record and the fresh form commit together or not at all.
 *
 * The write hooks are deliberately *not* reset here: `useDeliveryWrite` takes the
 * record as its required `identity` and closes its own generation when that
 * changes, which is what drops a sentence about 12 and a Try again that would
 * re-send 12's request. This hook is only for what the screen alone knows.
 */
import { useState } from "react";

/**
 * @param record Which record this surface's state is about, as one comparable
 *   value — `projectId`, or `` `${projectId}/${documentId}` `` where the route
 *   has two. Compared with `!==`, so it must be a primitive and not a fresh
 *   object each render.
 * @param reseed Put the surface back to how it opens on a record it has not seen
 *   before. Called *during* the render that first sees the new one, so it may
 *   only set state on this component — never a request, a focus move or a
 *   navigation.
 */
export function useReseedWhenRecordChanges(record: string | number, reseed: () => void): void {
  const [servedBy, setServedBy] = useState(record);
  if (servedBy !== record) {
    setServedBy(record);
    reseed();
  }
}
