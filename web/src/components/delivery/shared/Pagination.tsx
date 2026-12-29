/**
 * Offset pagination, the one shape every delivery list uses (limit 1–100,
 * default 50, offset ≥ 0).
 *
 * The range is stated from `total`, which the server computes over the same
 * WHERE as the page — nothing here is derived from the number of rows that
 * happened to arrive. A total the server has not sent yet renders no range at
 * all rather than a guessed one.
 */
import { useEffect, useRef } from "react";

/** The offset of the last page that still has rows on it. */
export function lastPageOffset(total: number, limit: number): number {
  if (total <= 0 || limit <= 0) return 0;
  return Math.floor((total - 1) / limit) * limit;
}

export interface LastValidPageOptions {
  offset: number;
  limit: number;
  /** The server's own count, or `undefined` before it has answered. */
  total: number | undefined;
  onOffsetChange: (offset: number) => void;
}

/**
 * Step a window that has fallen off the end back onto the last page with rows.
 *
 * A list drains under the person reading it: accept the last review on page 2
 * and the total drops from 51 to 50 while `offset` is still 50. What the server
 * then answers is an empty page, which is true but useless — the rows are all on
 * page 1, and a screen that renders the empty answer says "nothing is waiting"
 * about a queue of fifty.
 *
 * Returns whether the window is currently past the end, so the screen can hold
 * back that claim for the render before the step-back lands.
 */
export function useLastValidPage({ offset, limit, total, onOffsetChange }: LastValidPageOptions): boolean {
  const known = typeof total === "number" && Number.isFinite(total);
  /* `offset > 0` as well: at the first page there is nowhere to step back to,
     and an empty first page really is an empty list. */
  const pastEnd = known && offset > 0 && offset >= total;
  const target = pastEnd && known ? lastPageOffset(total, limit) : null;
  // Through a ref: the screens pass a fresh closure every render, and this must
  // fire on the window moving rather than on each re-render.
  const change = useRef(onOffsetChange);
  change.current = onOffsetChange;
  useEffect(() => {
    if (target === null) return;
    change.current(target);
  }, [target]);
  return pastEnd;
}

export interface PaginationProps {
  /** What the list is called, for the control's accessible name. */
  label: string;
  offset: number;
  limit: number;
  total: number | undefined;
  onOffsetChange: (offset: number) => void;
  /** A page change while a read is in flight is refused, not queued. */
  busy?: boolean;
}

export function Pagination({ label, offset, limit, total, onOffsetChange, busy = false }: PaginationProps) {
  const known = typeof total === "number" && Number.isFinite(total);
  const first = offset + 1;
  const last = known ? Math.min(offset + limit, total) : offset + limit;
  /**
   * A window that starts past the end names no rows.
   *
   * It happens when a page drains — accept the last review on page 2 and the
   * total drops to 50 while `offset` is still 50 — and `51–50 of 50` is not a
   * range, it is two numbers in the wrong order. The screens step back to the
   * last page that still has rows on it; this is what is stated for the render
   * in between, and it is the floor under any caller that forgets to.
   */
  const past = known && offset >= total;
  const hasPrevious = offset > 0;
  const hasNext = known ? offset + limit < total : false;
  if (!hasPrevious && !hasNext) return null;

  const go = (next: number) => {
    if (busy) return;
    onOffsetChange(Math.max(0, next));
  };

  return (
    <nav className="delivery-pagination" aria-label={`${label} pages`}>
      <button
        type="button"
        className="action action--quiet"
        aria-disabled={!hasPrevious || busy ? true : undefined}
        onClick={() => { if (hasPrevious) go(offset - limit); }}
      >
        Previous
      </button>
      <p className="delivery-pagination__range" aria-live="polite">
        {!known ? `From ${first}` : past ? `0 of ${total}` : `${first}–${last} of ${total}`}
      </p>
      <button
        type="button"
        className="action action--quiet"
        aria-disabled={!hasNext || busy ? true : undefined}
        onClick={() => { if (hasNext) go(offset + limit); }}
      >
        Next
      </button>
    </nav>
  );
}
