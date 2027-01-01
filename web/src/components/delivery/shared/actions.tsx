/**
 * Server authority, rendered.
 *
 * Every control on a delivery screen reads its own `ActionState` from the
 * response — `authorized`, `eligible`, `reason`. Nothing here computes
 * authority from a role: that is the one rule these screens cannot bend, because
 * the backend resolves project authority per request from the live `users.role`
 * *and* the membership row, and a frontend guess would be a different answer.
 *
 * - `authorized: false` → the control is not rendered at all. The contract
 *   guarantees `reason: null` there, so there is nothing to explain and
 *   explaining it would leak what `my_authority` already says.
 * - `eligible: false` → the control is omitted, or shown disabled with the
 *   server's reason where the reason is something the person can act on.
 * - `eligible: null` → not decidable at read time; the control is shown and the
 *   write's own error is the answer.
 */
import type { ReactNode } from "react";

import { isActionLive } from "../../../lib/deliveryApi";
import type { ActionLike } from "../../../lib/deliveryApi";
import { reasonText } from "./errors";

/**
 * Re-exported, not re-implemented.
 *
 * The predicate now lives in `deliveryApi` beside `ActionState`, because
 * `useDeliveryWrite` refuses every write on it — the button and the request can
 * then only ever read the same rule. This module keeps the name every screen
 * already imports and builds the three-way visibility below on top of it.
 */
export { isActionLive };

export type ActionVisibility = "hidden" | "enabled" | "disabled";

export interface ResolvedAction {
  visibility: ActionVisibility;
  /** The server's reason, as readable copy, when there is one worth showing. */
  reason: string | null;
  /** The stable code behind `reason`, for tests and for `data-` attributes. */
  code: string | null;
}

/**
 * Reasons worth putting in front of a person: each one names something they can
 * do about it — hand the acceptance to someone else, empty the milestone,
 * reassign the task. The rest are states the screen already shows (a task not in
 * review is visibly not in review), so a disabled control with a restatement
 * would be noise; those are omitted instead.
 */
const EXPLAINED_REASONS = new Set<string>([
  "SELF_ACCEPTANCE_FORBIDDEN",
  "LAST_MANAGER",
  "MEMBER_HAS_TASKS",
  "MILESTONE_NOT_EMPTY",
  "ASSIGNEE_NOT_MEMBER",
  "MEMBER_ROLE_NOT_ELIGIBLE",
  "CANNOT_UNCOMMIT_ACCEPTED",
  "WEIGHT_IMMUTABLE",
  "USER_HAS_DELIVERY_HISTORY",
  /**
   * W6, §5.2: the one documents reason this set has to carry.
   *
   * `document.upload_revision` publishes `eligible: false` with an ordered
   * reason — `DOCUMENT_ARCHIVED` first, then this — and the document record's
   * Upload control is a plain `ActionButton`, so an unexplained reason simply
   * **removed** it: a visitor looking at a document that has reached its
   * revision ceiling found no Upload control and no reason for its absence
   * anywhere on the screen. The §11 sentence names something they can act on
   * ("Start a new document instead"), which is exactly this set's rule.
   *
   * `DOCUMENT_ARCHIVED` stays out on purpose: the record wears an Archived chip
   * beside its title and an Unarchive control under it, so a disabled Upload
   * restating it would be the noise this set exists to avoid. The revision
   * ceiling has no such cue — nothing on the screen counts revisions against a
   * limit. The revision rows' own reasons (`SELF_APPROVAL_FORBIDDEN`,
   * `EXPORT_TOO_LARGE`) are answered by `documents/errors.ts`'s own set, which
   * this one deliberately does not absorb: those controls are drawn per row.
   */
  "DOCUMENT_REVISION_LIMIT_REACHED",
]);

export function resolveAction(state: ActionLike | undefined | null): ResolvedAction {
  // The one predicate the write hook also refuses on, so "enabled" here and
  // "the request will be sent" there cannot come apart.
  if (isActionLive(state)) return { visibility: "enabled", reason: null, code: state?.reason ?? null };
  if (!state || !state.authorized) return { visibility: "hidden", reason: null, code: null };
  // `eligible: false` — the server has already decided against this one.
  const explained = state.reason !== null && EXPLAINED_REASONS.has(state.reason);
  return {
    visibility: explained ? "disabled" : "hidden",
    reason: explained ? reasonText(state.reason) : null,
    code: state.reason,
  };
}

export interface ActionButtonProps {
  action: ActionLike | undefined | null;
  children: ReactNode;
  onClick: () => void;
  /** Pending keeps the control focusable: `aria-disabled`, never `disabled`. */
  pending?: boolean;
  className?: string;
  type?: "button" | "submit";
}

/**
 * A control gated on one `ActionState`.
 *
 * While pending it stays mounted, focusable and in the tab order with
 * `aria-disabled` — disabling the focused element blurs it, which drops a
 * keyboard-only visitor to `<body>` mid-action — and the handler refuses the
 * repeat instead.
 */
export function ActionButton({ action, children, onClick, pending = false, className = "action", type = "button" }: ActionButtonProps) {
  const resolved = resolveAction(action);
  if (resolved.visibility === "hidden") return null;
  const blocked = resolved.visibility === "disabled";
  return (
    <button
      type={type}
      className={className}
      aria-disabled={blocked || pending ? true : undefined}
      aria-describedby={undefined}
      title={resolved.reason ?? undefined}
      data-reason={resolved.code ?? undefined}
      onClick={() => {
        if (blocked || pending) return;
        onClick();
      }}
    >
      {children}
      {resolved.reason ? <span className="delivery-reason"> — {resolved.reason}</span> : null}
    </button>
  );
}
