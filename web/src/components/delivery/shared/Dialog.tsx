/**
 * The one dialog the delivery screens use.
 *
 * Keyboard-only operation is a requirement on this surface, so all four parts
 * are here rather than per screen: the focus moves in on open, Tab cycles inside
 * and cannot leave, Escape closes, and focus returns to whatever opened it. The
 * trigger is captured at open time (`document.activeElement`) rather than passed
 * in, because the control that opened a dialog is not always the one a screen
 * would name — a row's menu item, a board card, a queue row all open the same
 * dialog.
 */
import { useCallback, useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";

const FOCUSABLE = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

export interface DialogProps {
  open: boolean;
  title: string;
  /** Shown under the title, as the dialog's description. */
  description?: ReactNode;
  onClose: () => void;
  children: ReactNode;
  /** The footer controls. Rendered inside the trap, after the body. */
  footer?: ReactNode;
  /** Escape and the backdrop are ignored while a write is in flight. */
  busy?: boolean;
}

export function Dialog({ open, title, description, onClose, children, footer, busy = false }: DialogProps) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const returnToRef = useRef<HTMLElement | null>(null);
  const titleId = useId();
  const descriptionId = useId();

  const focusables = useCallback((): HTMLElement[] => {
    const panel = panelRef.current;
    if (!panel) return [];
    return Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
      (element) => element.getAttribute("aria-hidden") !== "true",
    );
  }, []);

  // Remember the trigger and move focus in. Reading `activeElement` at open is
  // what makes focus return correct for every caller.
  useEffect(() => {
    if (!open) return;
    const active = document.activeElement;
    returnToRef.current = active instanceof HTMLElement ? active : null;
    const first = focusables()[0] ?? panelRef.current;
    first?.focus();
    return () => {
      const trigger = returnToRef.current;
      returnToRef.current = null;
      // Only if it is still in the document: a dialog that deleted its own row
      // has no trigger to go back to, and focusing a detached node is a no-op
      // that silently leaves the keyboard on `<body>`.
      if (trigger && trigger.isConnected) {
        trigger.focus();
        return;
      }
      // The trigger left with the record it acted on — a decided review leaves
      // the queue, an accepted card changes column, a deleted milestone is
      // gone. The keyboard then goes to the page's own main region rather than
      // to `<body>`, from where Tab starts again at the browser chrome.
      const main = document.getElementById("main");
      if (!main) return;
      if (!main.hasAttribute("tabindex")) main.setAttribute("tabindex", "-1");
      main.focus();
    };
  }, [open, focusables]);

  if (!open) return null;

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      if (!busy) onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const items = focusables();
    if (items.length === 0) {
      event.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || !panelRef.current?.contains(active))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  return (
    <div className="delivery-dialog__backdrop" onMouseDown={() => { if (!busy) onClose(); }}>
      {/* The panel stops the backdrop's dismissal; the handlers below are for
          pointer and keyboard users of the panel itself, not a control. */}
      <div
        className="delivery-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        ref={panelRef}
        tabIndex={-1}
        onKeyDown={onKeyDown}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <h2 className="delivery-dialog__title" id={titleId}>{title}</h2>
        {description ? (
          <p className="delivery-dialog__description" id={descriptionId}>{description}</p>
        ) : null}
        <div className="delivery-dialog__body">{children}</div>
        {footer ? <div className="delivery-dialog__footer">{footer}</div> : null}
      </div>
    </div>
  );
}
