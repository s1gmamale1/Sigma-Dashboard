/** The shared delivery UI, in one import for the screen modules. */
/* The shared Glass Console delivery styling travels with it, so a screen
   cannot import the components and miss the sheet they are drawn against. */
import "./delivery.css";
import "./shared.css";

export { ActionButton, isActionLive, resolveAction } from "./actions";
export type { ActionVisibility, ResolvedAction } from "./actions";
export { deliveryMessage, reasonText } from "./errors";
export type { DeliveryErrorKind, DeliveryMessage } from "./errors";
export { Dialog } from "./Dialog";
export type { DialogProps } from "./Dialog";
export { MOBILE_QUERY, useCloseWhenReadOnly, useCompactShell, useMobileReadOnly } from "./useMobileReadOnly";
export { Pagination } from "./Pagination";
export type { PaginationProps } from "./Pagination";
export { AcceptDialog, ReopenDialog, REOPEN_REASON_MAX } from "./TaskDecisionDialogs";
export { countLabel } from "./text";
export type { DecisionDialogProps } from "./TaskDecisionDialogs";
