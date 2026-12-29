/**
 * "Ask that read again" — the one control, wherever a delivery read fails.
 *
 * A read that fails with no data is a dead end without it: the screen says the
 * records are unavailable and the only way back is a browser reload. Every
 * projects screen gets one from `ScreenState`; the Reviews queue renders its own
 * read states and so had none at all, on the one delivery screen that is fully
 * usable from a phone.
 *
 * What is shared is not the markup — the queue's states are its own — but the
 * two behaviours that are easy to get wrong and invisible when they are:
 *
 * 1. **The press is held by the retry's own promise, not by the query's pending
 *    flags.** Refetching a query that failed with no data resets `error` to null
 *    and `status` to pending (query-core's `fetchState`), so the error block —
 *    and the button inside it, under the visitor's keyboard — would be replaced
 *    by a bare loading line mid-press. React Query also notifies its observers
 *    from a scheduler, so the render right after the press still reads the old
 *    values. `refetch` settles with a result object either way, which is the
 *    read's own end rather than a guess about when it ended.
 * 2. **The focus the control was holding parks on the live region.** The button
 *    goes when the records arrive — that is the point — and it is the element
 *    the keyboard is on, so focus would fall to `<body>`. It is taken back only
 *    from `<body>`: anywhere else is a place the visitor went.
 */
import { useLayoutEffect, useRef, useState } from "react";

export interface RetryControl {
  /** The host the focus parks on: an element mounted in every state. */
  host: React.MutableRefObject<HTMLDivElement | null>;
  /** The button itself; its absence after a press is what the park watches for. */
  control: React.MutableRefObject<HTMLButtonElement | null>;
  /** This visitor's own ask is out — what `aria-disabled` and the held copy read. */
  retrying: boolean;
  /** Press. A second press while the first ask is out is refused, not sent. */
  retry: () => void;
}

/**
 * @param ask what a press performs — a query's `refetch`. `undefined` when
 * there is nothing to re-ask (a concealed read is the server's answer, not an
 * outage), in which case a press does nothing and the caller renders no button.
 */
export function useRetryControl(ask: (() => unknown) | undefined): RetryControl {
  const host = useRef<HTMLDivElement | null>(null);
  const control = useRef<HTMLButtonElement | null>(null);
  /** The visitor pressed Retry, so their focus is this component's to look after. */
  const pressed = useRef(false);
  const [retrying, setRetrying] = useState(false);
  // Layout effect: focus is restored before paint, so nothing renders a frame
  // with the keyboard sitting on the document. Runs after every render, because
  // what it watches for is the render the control disappeared in.
  useLayoutEffect(() => {
    if (!pressed.current || control.current) return;
    pressed.current = false;
    if (document.activeElement === document.body) host.current?.focus();
  });
  const retry = () => {
    if (retrying || !ask) return;
    pressed.current = true;
    setRetrying(true);
    void Promise.resolve(ask()).finally(() => setRetrying(false));
  };
  return { host, control, retrying, retry };
}
