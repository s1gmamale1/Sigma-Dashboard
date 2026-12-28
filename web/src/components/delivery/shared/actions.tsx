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

import type { ActionState } from "../../../lib/deliveryApi";
import { reasonText } from "./errors";

export type ActionVisibility = "hidden" | "enabled" | "disabled";

export interface ResolvedAction {
  visibility: ActionVisibility;
  /** The server's reason, as readable copy, when there is one worth showing. */
  reason: string | null;
  /** The stable code behind `reason`, for tests and for `data-` attributes. */
  code: ActionState["reason"];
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
]);

export function resolveAction(state: ActionState | undefined | null): ResolvedAction {
  if (!state || !state.authorized) return { visibility: "hidden", reason: null, code: null };
  if (state.eligible === false) {
    const explained = state.reason !== null && EXPLAINED_REASONS.has(state.reason);
    return {
      visibility: explained ? "disabled" : "hidden",
      reason: explained ? reasonText(state.reason) : null,
      code: state.reason,
    };
  }
  // true, or null — "not decidable at read time", where the write answers.
  return { visibility: "enabled", reason: null, code: state.reason };
}

/**
 * Is the server *still* offering this action?
 *
 * The question every open write surface has to re-ask on each render, not only
 * the control that launched it. Every write refetches the reads it moved, and a
 * refetch may answer with the same record carrying a narrower authority: an
 * acceptance handed to someone else comes back `authorized: false`, a submitter
 * accepting their own work comes back `SELF_ACCEPTANCE_FORBIDDEN`, a manager
 * demoted mid-edit loses `project.update`. The launching button reads that same
 * `ActionState` through `ActionButton` and disappears with it — a dialog, a
 * disclosure or a confirm handler that did not re-read it would be the one thing
 * on the screen still acting on authority the server has withdrawn.
 *
 * "Enabled" and not merely "not hidden": a `disabled` control is one the server
 * has already refused, so submitting it would be a request we know the answer
 * to. An absent map fails closed, which is also the authority rule.
 */
export function isActionLive(state: ActionState | undefined | null): boolean {
  return resolveAction(state).visibility === "enabled";
}

export interface ActionButtonProps {
  action: ActionState | undefined | null;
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
