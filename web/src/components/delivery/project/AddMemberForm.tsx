/**
 * Add a member — `POST /projects/{id}/members`, picking from
 * `GET /projects/{id}/member-candidates`.
 *
 * The candidate read is authorized exactly like `member.add` itself, so the
 * picker follows the project's own `allowed_actions` and not the administration
 * area: a Project Manager may add members and now has a list to choose from.
 * (Before that route existed the only readable account list was the admin-only
 * `GET /administration/users`, so a manager was told to find an administrator.)
 *
 * Two things the server decides and this form never recomputes:
 *
 * - **Who is a candidate.** The route already excludes inactive accounts and
 *   anyone holding a membership row, which are the two cases the write answers
 *   404 and 409 `ALREADY_MEMBER` for. Filtering again here would only diverge.
 * - **Who may be a manager.** `can_manage` *is* the write's own
 *   `_eligible_for_manager` predicate, so the Manager option exists only for a
 *   candidate the write would accept as one. The form cannot compose a 422
 *   `MEMBER_ROLE_NOT_ELIGIBLE`.
 *
 * `q` and the page are query parameters on that read, and `total` is the
 * server's count after `q` and the exclusion — "2 of 140" is two fields, not a
 * length this screen measured. The search is committed on submit rather than
 * per keystroke: each keystroke would otherwise be a staff-directory read.
 *
 * An add whose outcome is unknown outlives the pick it was made for: the notice
 * is a `WriteNoticeList` drawn from `outstanding`, it names the candidate the
 * request went out for, one entry per candidate, and it sits **outside** the
 * branch that draws the picker — so neither a refetch that withdraws
 * `member.add` nor a rotation past the compact breakpoint takes the report with
 * the picker. That is Leo's G4 ruling; see the `identity` note below for what it
 * replaced. This form is therefore mounted whatever the width: the panel above
 * no longer decides, because the outcomes it would be unmounting are this hook's
 * own state.
 */
import { useMemo, useState } from "react";

import {
  deliveryApi,
  guardKeys,
  projectReadKeys,
  useDeliveryWrite,
  useProjectMemberCandidates,
} from "../../../lib/deliveryApi";
import type { ActionState, MemberCandidateList, MemberOut } from "../../../lib/deliveryApi";
import { isActionLive, rowLabel, useMobileReadOnly, useReseedWhenRecordChanges } from "../shared";
import { ScreenState, WriteNoticeList } from "./parts";

/** One page of the picker. The route allows 1–100; a picker wants a short list. */
const PAGE = 20;

export interface AddMemberFormProps {
  projectId: number;
  /** `member.add` from the project's own `allowed_actions`. */
  action: ActionState | undefined;
  /** How a notice names this project once the screen has left it. */
  projectName?: string;
}

export function AddMemberForm({ projectId, action, projectName }: AddMemberFormProps) {
  // `authorized: false` renders no picker — the contract guarantees no reason
  // there, so there is nothing to explain — and asks the server for nothing
  // either. It is not "nothing at all": an add this form has already sent and
  // not yet had an answer to is still reported below, outside that branch.
  // Read on every render from the project record the panel re-reads, so a
  // refetch that withdraws `member.add` takes the picker with it; `isActionLive`
  // rather than `authorized` so an add the server has already ruled out does not
  // get a picker and a candidate read either.
  const authorized = isActionLive(action);
  const readOnly = useMobileReadOnly();
  /**
   * Is there a picker at all?
   *
   * The compact shell renders no write control on the projects screens, so there
   * is none down here — but the *report* is not a control, and this form is
   * where an unconfirmed add is reported. Measured here rather than by the panel
   * above choosing not to render this form, which is what used to happen: a
   * rotation past 860px unmounted the whole form, and the retained outcome is
   * this hook's own state, so a 500 the person was still deciding what to do
   * about disappeared with the picker. Same rule as a withdrawal — the sentence
   * stays, the Try again goes (`blocked` below, and `readOnly` on the notice).
   */
  const offering = authorized && !readOnly;

  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [userId, setUserId] = useState("");
  const [kind, setKind] = useState<"manager" | "member">("member");
  /**
   * The chosen candidate belongs to the project they were chosen *for*.
   *
   * One Members panel serves every `/projects/:projectId/members`, so a walk to
   * an already-cached sibling is a prop change and this form is re-rendered, not
   * remounted: the picked account, the search and the page all stayed, and `Add`
   * posts to the **current** `projectId`. The candidate lists differ by project
   * by construction — `member.candidates` excludes accounts that already hold a
   * membership row — so a pick carried across is an account chosen because they
   * were *not* a member of the project that has left. Re-seeded like every other
   * draft whose record changed; see `useReseedWhenRecordChanges`.
   */
  useReseedWhenRecordChanges(projectId, () => {
    setDraft("");
    setQ("");
    setOffset(0);
    setUserId("");
    setKind("member");
  });

  const params = useMemo(
    () => ({ limit: PAGE, offset, ...(q === "" ? {} : { q }) }),
    [offset, q],
  );
  const candidates = useProjectMemberCandidates(projectId, params, offering);
  /* Declared above the write because its identity reads it: the candidate's
     name is resolved as the request goes out, from the list the person chose
     from. */
  const items = candidates.data?.items ?? [];

  const add = useDeliveryWrite<{ user_id: number; kind: "manager" | "member" }, MemberOut>({
    run: (body, ctx) => deliveryApi.addMember(projectId, body, { idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /**
     * The project this form adds into — and **not** the candidate chosen for it.
     *
     * A create has no row of its own, so the collection it creates into is what
     * navigation changes: a walk to a sibling project closes the generation this
     * form's sentence and its Try again belong to, and the answer to a request
     * still out is reported on the shell, naming the candidate it was for.
     *
     * The candidate was in this key until Leo un-waived G4, and the reason it
     * was is still true: an add refused for candidate X ("that person is already
     * a member") is not a sentence about candidate Y. What a generation change
     * cannot do is say so — it is the display *and* the offer, so picking
     * another candidate dropped X's outcome (`setOutcomes([])`) and withdrew
     * `canRetry` with it. An add that ended with an **unknown** outcome ("this
     * may have landed") was therefore erased by the next pick, with nothing left
     * to re-send under the key it was minted with and no way to find out whether
     * a membership row exists.
     *
     * Attribution is what that was about, and the notice below answers it by
     * **naming** the candidate instead of forgetting them: one entry per target,
     * labelled as the request goes out, so X's sentence says X while the picker
     * shows Y — under a Try again that re-sends X's own request. Y's press is a
     * new intent under a new key; the key and the call it was minted for live in
     * one `WriteIntent` and never travel apart.
     */
    identity: {
      key: guardKeys.project(projectId),
      /**
       * One entry per candidate, not one per picker.
       *
       * An outcome is filed against the object `If-Match` locks, and a create
       * locks none — so both adds went into the same entry: candidate B's press
       * replaced candidate A's unconfirmed 500, and B landing cleared it
       * outright. A's original-key Try again is the only way to find out whether
       * a membership row exists, so that is the whole of G4 happening once more
       * through the one door the identity change no longer closes. The candidate
       * is the subject of the request, so it names the report; the request
       * itself — key, body, `If-Match`, the in-flight guard — is untouched.
       */
      subject: (body) => body.user_id,
      label: (body) =>
        rowLabel(
          projectName ?? `Project ${projectId}`,
          items.find((candidate) => candidate.user_id === body.user_id)?.display_name ?? `Account ${body.user_id}`,
        ),
    },
    // The project record's own `member.add`, re-read by the panel above on
    // every render. Unmounting this form is what usually answers a withdrawal
    // (`authorized` below), but the write refuses on the same fact — a press
    // that raced the refetch, or a retry pressed in the same frame, sends
    // nothing.
    authority: () => action,
    // A create guards nothing: there is no membership row yet.
    guards: () => null,
    /* The Members panel renders this form only at wide widths, where the
       projects screens may be written to; the write declares the same gate so
       it does not depend on that. */
    blocked: readOnly,
    /**
     * The picker is cleared only where the account it is pointing at is the one
     * that has just been added.
     *
     * A retry outlives the pick it was made for now that the candidate is not in
     * the key, so this callback can arrive while the person is composing the
     * *next* add: a replayed receipt for candidate X landing under candidate Y's
     * selection must not empty the field they are standing in. The published
     * callback is the committed render's, so `userId` here is the selection as
     * it is now.
     */
    onSuccess: (_result, body) => {
      if (userId !== String(body.user_id)) return;
      setUserId("");
      setKind("member");
    },
  });

  const chosen = items.find((candidate) => String(candidate.user_id) === userId) ?? null;
  // The chosen candidate decides the kinds on offer. A selection that was
  // "manager" falls back the moment it points at a candidate the write would
  // refuse as one, so the submitted kind is always one the server accepts.
  const effectiveKind = chosen?.can_manage ? kind : "member";

  /**
   * Apply a query. The text is a parameter rather than read off `draft`,
   * because Clear sets the draft and searches in the same handler — and a state
   * setter does not change the value this closure already captured, so
   * `search()` there re-applied the query it was meant to drop.
   */
  const search = (text: string = draft) => {
    setOffset(0);
    setUserId("");
    setQ(text.trim());
  };

  const submit = () => {
    const id = Number(userId);
    if (add.pending || !authorized || !Number.isSafeInteger(id) || id <= 0) return;
    void add.submit({ user_id: id, kind: effectiveKind });
  };

  const total = candidates.data?.total ?? 0;
  const shownFrom = total === 0 ? 0 : offset + 1;
  const shownTo = offset + items.length;

  const picker = offering ? (
    <div className="delivery-add-member">
      <h3 className="delivery-subhead">Add a member</h3>

      {/* Its own form: a submit here searches, and nesting it inside the add
          form below would be invalid markup with two meanings for Enter. */}
      <form
        className="delivery-form delivery-form--inline"
        role="search"
        onSubmit={(event) => { event.preventDefault(); search(); }}
      >
        <label className="field-label" htmlFor={`project-${projectId}-candidate-q`}>Search accounts</label>
        <input
          id={`project-${projectId}-candidate-q`}
          className="field"
          type="search"
          value={draft}
          readOnly={add.pending}
          onChange={(event) => setDraft(event.target.value)}
        />
        <button type="submit" className="action action--quiet">Search</button>
        {q === "" ? null : (
          <button
            type="button"
            className="action action--quiet"
            onClick={() => { setDraft(""); search(""); }}
          >
            Clear
          </button>
        )}
      </form>

      <ScreenState
        state={candidates}
        empty="No accounts are available to add."
        ready={(list: MemberCandidateList) =>
          list.items.length === 0 ? (
            <p className="support">
              {q === ""
                ? "Every active account is already on this project."
                : `No account matches “${q}”.`}
            </p>
          ) : (
            <form
              className="delivery-form delivery-form--inline"
              onSubmit={(event) => { event.preventDefault(); submit(); }}
            >
              <label className="field-label" htmlFor={`project-${projectId}-member-user`}>Account</label>
              <select
                id={`project-${projectId}-member-user`}
                className="field"
                value={userId}
                onChange={(event) => setUserId(event.target.value)}
              >
                <option value="">Choose an account</option>
                {list.items.map((candidate) => (
                  <option key={candidate.user_id} value={String(candidate.user_id)}>
                    {candidate.display_name} ({candidate.username})
                  </option>
                ))}
              </select>

              <label className="field-label" htmlFor={`project-${projectId}-member-kind`}>Project role</label>
              <select
                id={`project-${projectId}-member-kind`}
                className="field"
                value={effectiveKind}
                onChange={(event) => setKind(event.target.value as "manager" | "member")}
              >
                <option value="member">Member</option>
                {chosen?.can_manage ? <option value="manager">Manager</option> : null}
              </select>

              <button
                type="submit"
                className="action"
                aria-disabled={add.pending || userId === "" ? true : undefined}
              >
                Add member
              </button>
            </form>
          )
        }
      />

      <p className="support" aria-live="polite">
        {total === 0 ? "No candidates." : `Showing ${shownFrom}–${shownTo} of ${total}`}
      </p>
      <div className="delivery-pager">
        <button
          type="button"
          className="action action--quiet"
          aria-disabled={offset === 0 ? true : undefined}
          onClick={() => { if (offset > 0) { setUserId(""); setOffset(Math.max(0, offset - PAGE)); } }}
        >
          Previous
        </button>
        <button
          type="button"
          className="action action--quiet"
          aria-disabled={shownTo >= total ? true : undefined}
          onClick={() => { if (shownTo < total) { setUserId(""); setOffset(offset + PAGE); } }}
        >
          Next
        </button>
      </div>
    </div>
  ) : null;

  return (
    <>
      {picker}
      {/*
        Every add this form is still waiting on, one entry per target, each
        naming the candidate its request was sent for and each re-reading
        `member.add` from the project record on every render.

        Outside the `offering` branch above, which is the whole of G4: the
        refetch an unknown outcome performs is the likeliest place a withdrawal
        arrives, so the render that takes this form away is usually the one that
        was about to report the add it had just refused — and the sentence went
        with it. Here the withdrawal takes the Try again (`canRetry` is that same
        authority) and leaves the sentence, which is what happened. A rotation
        past 860px is the same removal through another door, and it is answered
        the same way: `readOnly` takes the button, the sentence stays.

        A list rather than one `WriteNotice`, for the reason the Members table
        above has one: this notice has to say *who* was not added. A bare notice
        renders no subject line, so a failed add was one sentence floating over a
        picker already pointing at somebody else.
      */}
      <WriteNoticeList outcomes={add.outstanding} pending={add.pending} readOnly={readOnly} />
    </>
  );
}
