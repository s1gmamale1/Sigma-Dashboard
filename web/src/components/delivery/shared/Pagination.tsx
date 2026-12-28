/**
 * Offset pagination, the one shape every delivery list uses (limit 1–100,
 * default 50, offset ≥ 0).
 *
 * The range is stated from `total`, which the server computes over the same
 * WHERE as the page — nothing here is derived from the number of rows that
 * happened to arrive. A total the server has not sent yet renders no range at
 * all rather than a guessed one.
 */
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
        {known ? `${first}–${last} of ${total}` : `From ${first}`}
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
