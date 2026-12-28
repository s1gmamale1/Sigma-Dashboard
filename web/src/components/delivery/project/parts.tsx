/**
 * The small pieces every projects screen shares.
 *
 * Nothing here derives a number the API did not send. `Ratio` is printed as the
 * server's two numbers — "120 of 260" — and never as a percentage, because a
 * rounded percentage is what makes 99.6% read as finished; completion is
 * `complete`, a field, and it is the only thing that says "Complete".
 */
import { useId } from "react";
import type { CSSProperties, ReactNode } from "react";

import type { ApiError } from "../../../lib/api";
import type { ProgressOut, ProjectSummary } from "../../../lib/deliveryApi";
import { deliveryMessage } from "../shared";

/** The contract's `Ratio`, named through the summary that carries it. */
export type Ratio = ProjectSummary["progress"]["ratio"];

/* -------------------------------------------------------------------------- */
/* Read state                                                                  */
/* -------------------------------------------------------------------------- */

export interface ReadState<T> {
  data: T | undefined;
  isLoading: boolean;
  error: unknown;
  denied?: boolean;
  concealed?: boolean;
  preview?: boolean;
}

/**
 * Loading, unavailable, empty or ready — in that order, and decided before the
 * first row renders. React Query keeps the last successful `data` through a
 * later failure, which is why "ready" is last and never shares the screen with
 * an error banner.
 */
export function ScreenState<T>({ state, empty, ready }: { state: ReadState<T>; empty: string; ready: (data: T) => ReactNode }) {
  if (state.preview) return <p className="support">Sign in to see delivery records.</p>;
  if (state.isLoading) return <p className="support" role="status">Loading records…</p>;
  if (state.error !== null && state.error !== undefined) {
    return <p className="support" role="status">These records are unavailable right now.</p>;
  }
  if (state.concealed || state.data === undefined) return <p className="support">{empty}</p>;
  return <>{ready(state.data)}</>;
}

/* -------------------------------------------------------------------------- */
/* Write outcome                                                               */
/* -------------------------------------------------------------------------- */

export interface WriteNoticeProps {
  error: ApiError | null;
  /** Re-sends the same intent under the same `Idempotency-Key`. */
  onRetry?: () => void;
  pending?: boolean;
}

/**
 * One write's outcome, in the words `deliveryMessage` fixed for the whole area.
 *
 * The region is mounted in every state with only its contents conditional: a
 * `role="status"` that appears with its text is not a live region, because the
 * text arrives with the node. Empty, it leaves the layout (`.delivery-notice`
 * is absolutely positioned when it has nothing to say) so a gapped grid parent
 * keeps no track for it.
 */
export function WriteNotice({ error, onRetry, pending = false }: WriteNoticeProps) {
  const message = deliveryMessage(error);
  return (
    <div className="delivery-notice" role="status" data-empty={message ? undefined : "true"}>
      {message ? (
        <>
          <p className="delivery-notice__message">{message.message}</p>
          {message.hint ? <p className="support">{message.hint}</p> : null}
          {Object.entries(message.fields).map(([field, text]) => (
            <p className="support" key={field}>{field}: {text}</p>
          ))}
          {message.retryable && onRetry ? (
            <button type="button" className="action action--quiet" aria-disabled={pending ? true : undefined} onClick={() => { if (!pending) onRetry(); }}>
              Try again
            </button>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Progress, stated from its own fields                                        */
/* -------------------------------------------------------------------------- */

/** "120 of 260" — the server's numerator and denominator, nothing rounded. */
export function ratioText(ratio: Ratio): string {
  return `${ratio.numerator} of ${ratio.denominator}`;
}

export interface ProgressBarProps {
  ratio: Ratio;
  complete: boolean;
  label: string;
}

/**
 * A bar whose width is the ratio and whose *wording* is the ratio too. The
 * visual fill is the only rounded thing on the screen, and it is decorative:
 * the accessible value is the pair of counts, and "Complete" comes from
 * `complete` alone.
 */
export function ProgressBar({ ratio, complete, label }: ProgressBarProps) {
  const share = ratio.denominator > 0 ? ratio.numerator / ratio.denominator : 0;
  return (
    <div className="delivery-progress">
      {/* Stage 2's track, driven by its own `--len` custom property. */}
      <div
        className="d-track"
        style={{ "--len": `${Math.min(100, Math.max(0, share * 100))}%` } as CSSProperties}
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={ratio.denominator}
        aria-valuenow={ratio.numerator}
        aria-valuetext={`${ratioText(ratio)} accepted weight`}
      >
        <span />
      </div>
      <p className="delivery-progress__text">
        <span className="delivery-progress__counts">{ratioText(ratio)} accepted weight</span>
        {complete ? <span className="chip chip--ok">Complete</span> : null}
      </p>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* The accepted-weight trend                                                   */
/* -------------------------------------------------------------------------- */

/**
 * `accepted_trend`, drawn. Weekly points the server computed; an empty trend is
 * a sentence, never a flat line through zero — a chart with no data drawn as a
 * line is a claim that the weeks exist and were empty.
 */
export function AcceptedTrend({ points }: { points: ProgressOut["accepted_trend"] }) {
  if (points.length === 0) return <p className="support">No accepted work has been recorded yet.</p>;
  const max = Math.max(...points.map((point) => point.accepted_weight), 1);
  const width = 100;
  const gap = 4;
  /* Each week keeps its own slot across the plot, but the mark inside it is
     capped: two weeks drawn as two half-width blocks read as a pair of panels,
     not as a trend. The slot, not the bar, is what carries the spacing. */
  const slot = width / points.length;
  /* The viewBox is stretched to the panel (`preserveAspectRatio: none`), so a
     bar's user units are ~7x wider on screen than they are tall: 2.5 units is
     a ~17px bar at 1440, where half a slot was a 340px block. */
  const barWidth = Math.min(slot - gap, 2.5);
  const inset = (slot - barWidth) / 2;
  const summary = points
    .map((point) => `week of ${point.week_start}: ${point.accepted_weight}`)
    .join(", ");
  return (
    <figure className="delivery-trend d-chart d-series-1">
      <svg
        className="d-chart__plot"
        viewBox={`0 0 ${width} 40`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`Accepted weight by week — ${summary}`}
      >
        {points.map((point, index) => {
          const height = (point.accepted_weight / max) * 36;
          return (
            <rect
              className="d-chart__bar"
              key={point.week_start}
              x={index * slot + inset}
              y={40 - height}
              width={barWidth}
              height={Math.max(height, 0.5)}
              rx={0.4}
            />
          );
        })}
      </svg>
      <figcaption className="support">
        Accepted weight by week, {points.length} {points.length === 1 ? "week" : "weeks"}
      </figcaption>
    </figure>
  );
}

/* -------------------------------------------------------------------------- */
/* Layout                                                                      */
/* -------------------------------------------------------------------------- */

/**
 * One titled region of a screen, on the shared opaque data card. The classes
 * are stage 2's `d-card` vocabulary rather than a second one invented here: the
 * card is where "data never sits on glass" is actually enforced.
 */
export function Panel({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  const id = useId();
  return (
    <section className="d-card delivery-panel" aria-labelledby={id}>
      <header className="d-card__head">
        <h2 className="d-card__title" id={id}>{title}</h2>
        {actions ? <div className="d-card__actions">{actions}</div> : null}
      </header>
      {children}
    </section>
  );
}

/** One label and its value. Both come from the response; neither is computed. */
export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="delivery-fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
