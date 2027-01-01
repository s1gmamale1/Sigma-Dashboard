/** The shared delivery UI, in one import for the screen modules. */
/* The shared Glass Console delivery styling travels with it, so a screen
   cannot import the components and miss the sheet they are drawn against. */
import "./delivery.css";
import "./shared.css";

export { ActionButton, isActionLive, resolveAction } from "./actions";
export type { ActionVisibility, ResolvedAction } from "./actions";
export { READ_FAILURE_MESSAGE, asReadFailure, deliveryMessage, reasonText } from "./errors";
export type { DeliveryErrorKind, DeliveryIntent, DeliveryMessage } from "./errors";
export { Dialog } from "./Dialog";
export type { DialogProps } from "./Dialog";
export { DRAFT_WAIT_LIMIT_MS, DraftConflict, DraftWaiting, draftRefresh, usePinnedDraft, useSupersededWait } from "./draft";
export type {
  DraftConflictProps,
  DraftRefresh,
  DraftWaitingProps,
  PinnedDraft,
  PinnedDraftOptions,
  SupersededWaitOptions,
  WaitState,
} from "./draft";
export { MOBILE_QUERY, useCloseWhenReadOnly, useCompactShell, useMobileReadOnly } from "./useMobileReadOnly";
export { useReseedWhenRecordChanges } from "./useRecordChange";
export { readAnswered, useClearWhenWithdrawn } from "./useWithdrawn";
export { useRetryControl } from "./useRetryControl";
export type { RetryControl } from "./useRetryControl";
export { Pagination, lastPageOffset, useLastValidPage } from "./Pagination";
export type { LastValidPageOptions, PaginationProps } from "./Pagination";
export { AcceptDialog, ReopenDialog, ACCEPT_NOTE_MAX, REOPEN_REASON_MAX } from "./TaskDecisionDialogs";
export { countLabel, rowLabel } from "./text";
export type { DecisionDialogProps } from "./TaskDecisionDialogs";
