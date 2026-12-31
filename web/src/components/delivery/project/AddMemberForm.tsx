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
import { ScreenState, WriteNotice } from "./parts";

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
  // `authorized: false` renders nothing at all — the contract guarantees no
  // reason there, so there is nothing to explain — and asks for nothing either.
  // Read on every render from the project record the panel re-reads, so a
  // refetch that withdraws `member.add` takes this form with it; `isActionLive`
  // rather than `authorized` so an add the server has already ruled out does not
  // get a picker and a candidate read either.
  const authorized = isActionLive(action);
  const readOnly = useMobileReadOnly();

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
  const candidates = useProjectMemberCandidates(projectId, params, authorized);
  /* Declared above the write because its identity reads it: the candidate's
     name is resolved as the request goes out, from the list the person chose
     from. */
  const items = candidates.data?.items ?? [];

  const add = useDeliveryWrite<{ user_id: number; kind: "manager" | "member" }, MemberOut>({
    run: (body, ctx) => deliveryApi.addMember(projectId, body, { idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /**
     * The project *and the candidate chosen for it*.
     *
     * A create has no row of its own, so the project is what navigation
     * changes — but inside one project this form is also re-pointed by the
     * picker, and an add refused for candidate X ("that person is already a
     * member") is not a sentence about candidate Y. Picking another candidate
     * closes the generation X's message and retry belonged to.
     *
     * The name is the candidate's too, resolved as the request goes out: a
     * refusal reported once the picker has moved on — or once the person has
     * left the project — named only "Academy Platform", which is true of every
     * press this form makes and tells them nothing about which one failed.
     */
    identity: {
      key: [...guardKeys.project(projectId), "candidate", userId],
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
    onSuccess: () => { setUserId(""); setKind("member"); },
  });

  const chosen = items.find((candidate) => String(candidate.user_id) === userId) ?? null;
  // The chosen candidate decides the kinds on offer. A selection that was
  // "manager" falls back the moment it points at a candidate the write would
  // refuse as one, so the submitted kind is always one the server accepts.
  const effectiveKind = chosen?.can_manage ? kind : "member";

  if (!authorized) return null;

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

  return (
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

      {/* The candidate is part of this write's identity, so it is part of this
          notice's too: the hook drops its own `error` when the picker moves,
          but the held message-and-callback pair is this component's state and
          a Try again in flight on candidate X otherwise stayed on screen,
          naming X, while the form showed Y. */}
      <WriteNotice
        error={add.error}
        onRetry={add.canRetry ? add.retry : undefined}
        pending={add.pending}
        identity={`${projectId}:candidate:${userId === "" ? "none" : userId}`}
      />
    </div>
  );
}
