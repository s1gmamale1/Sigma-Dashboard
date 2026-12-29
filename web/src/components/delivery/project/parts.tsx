/**
 * The small pieces every projects screen shares.
 *
 * Nothing here derives a number the API did not send. `Ratio` is printed as the
 * server's two numbers — "120 of 260" — and never as a percentage, because a
 * rounded percentage is what makes 99.6% read as finished; completion is
 * `complete`, a field, and it is the only thing that says "Complete".
 */
import { useEffect, useId, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";

import type { ApiError } from "../../../lib/api";
import type { ProgressOut, ProjectSummary } from "../../../lib/deliveryApi";
import { deliveryMessage, useRetryControl, type DeliveryMessage } from "../shared";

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
  /**
   * Ask the read again — what the Retry below presses.
   *
   * Optional only so a caller may hand this component a state it has assembled
   * by hand; every delivery screen passes its query object, which carries
   * `refetch`, so every delivery screen gets the control. Without it a failed
   * read is a dead end: the sentence says the records are unavailable and the
   * only way back is a browser reload.
   */
  refetch?: () => unknown;
}

/**
 * Loading, unavailable, empty or ready — in that order, and decided before the
 * first row renders. React Query keeps the last successful `data` through a
 * later failure, which is why "ready" is last and never shares the screen with
 * an error banner.
 *
 * The unavailable state carries a Retry, and has to: this component *replaces*
 * the subtree below it, so a read that fails takes every recovery control on
 * the screen with it. On the task record that was the edit dialog — a post-save
 * `GET` answering 503 unmounted the draft's own "Try again" and left one
 * sentence with nothing to press. The other two edit surfaces render their
 * dialog beside this component rather than inside it, so they kept theirs; the
 * control below is what makes the task surface recoverable too, and it answers
 * for every other delivery read in the same breath.
 *
 * Everything it has to say goes in one host that is mounted for every state,
 * records included — the same shape as `WriteNotice` and `DraftWaiting`, and
 * for the same two reasons. A `role="status"` that arrives with its text is not
 * reliably announced, and the Retry is the element the keyboard is on when the
 * records it asked for finally render, so the host is where that focus parks.
 * Empty, it leaves the layout (`project.css`) so no gapped grid pays a track
 * for a box with nothing in it.
 */
export function ScreenState<T>({
  state,
  empty,
  ready,
  describe,
}: {
  state: ReadState<T>;
  empty: string;
  ready: (data: T) => ReactNode;
  /**
   * How to turn a failed read into copy, where the area has a vocabulary for it.
   *
   * The W5 screens have none — every delivery read fails the same handful of
   * ways and "these records are unavailable" is the honest summary — but the
   * documents tab does: plan §12.3 holds it to a forceable, *named* state for
   * every row of §11, reads included, and "an unexplained blank panel is the
   * failure these prevent". So it passes `documentMessage`, and a read that
   * answered 500 or 413 says which of the two it was. Unset keeps the sentence
   * every other screen shows.
   */
  describe?: (error: unknown) => DeliveryMessage | null;
}) {
  /* The press-holding and the focus park are `useRetryControl`'s, shared with
     the Reviews queue, which renders its own read states beside this one. */
  const { host, control: retryControl, retrying, retry } = useRetryControl(state.refetch);
  const failed = state.error !== null && state.error !== undefined;
  const canRetry = (retrying || failed) && !state.denied && !state.concealed && !!state.refetch;
  const notice = state.preview ? (
    <p className="support">Sign in to see delivery records.</p>
  ) : /* A retry the visitor started outranks the query's own pending state:
       that state is what takes the control away from under their keyboard. */
  retrying || failed ? (
    <>
      {/* The area's own words for this refusal where it has them, and the
          general sentence where it does not. A retry in flight outranks both:
          what is happening now is the ask, not the answer it replaced. */}
      <p className="support">
        {retrying
          ? "Asking again…"
          : describe?.(state.error)?.message ?? "These records are unavailable right now."}
      </p>
      {retrying ? null : (() => {
        const hint = describe?.(state.error)?.hint ?? null;
        return hint ? <p className="support">{hint}</p> : null;
      })()}
      {canRetry ? (
        <button
          type="button"
          className="action action--quiet"
          ref={retryControl}
          aria-disabled={retrying || undefined}
          onClick={retry}
        >
          Retry
        </button>
      ) : null}
    </>
  ) : state.isLoading ? (
    <p className="support">Loading records…</p>
  ) : state.concealed || state.data === undefined ? (
    <p className="support">{empty}</p>
  ) : null;

  return (
    <>
      <div
        className="delivery-read-state"
        role="status"
        data-empty={notice ? undefined : "true"}
        ref={host}
        tabIndex={-1}
      >
        {notice}
      </div>
      {notice === null ? ready(state.data as T) : null}
    </>
  );
}

/* -------------------------------------------------------------------------- */
/* Write outcome                                                               */
/* -------------------------------------------------------------------------- */

export interface WriteNoticeProps {
  error: ApiError | null;
  /**
   * Re-sends the same intent under the same `Idempotency-Key`.
   *
   * It hands back the write's own promise where it has one, so the button below
   * can stay mounted and `aria-disabled` for exactly as long as the request is
   * in flight rather than being deleted the instant the error clears.
   *
   * `undefined` means there is nothing to re-send, or the server has withdrawn
   * the action behind it — pass `write.canRetry ? write.retry : undefined` and
   * the control follows the authority the launching button follows. It may go
   * `undefined` at any moment, including mid-retry, and the block below holds
   * the callback it started with rather than re-reading this prop.
   */
  onRetry?: () => void | Promise<unknown>;
  pending?: boolean;
  /**
   * The compact shell renders no write control, and a retry is a write.
   *
   * The message stays — it is what happened, and somebody who rotated their
   * phone after a failed save deserves to read it — but the control that would
   * re-send the request goes with every other one. Before this, a desktop write
   * that answered 503 on Milestones or Members left "Try again" live on a
   * surface marked `data-read-only="true"`, and pressing it issued the write.
   */
  readOnly?: boolean;
  /**
   * How to turn this error into copy. Defaults to `deliveryMessage`, the W5
   * vocabulary every screen in this folder shares.
   *
   * The documents tab passes `documentMessage` instead: its refusals are the 33
   * rows of plan §11, eleven of which hide behind one code in `details.reason`,
   * and none of them is in `deliveryMessage`'s table. Everything else about this
   * component — the held message-and-callback pair, the retry gate, the focus
   * park — is identical, which is why this is a parameter rather than a second
   * notice component.
   */
  describe?: (error: unknown) => DeliveryMessage | null;
  /**
   * What the retained message is **about** — the record, or whatever identity
   * the screen above serves many of through one mounted component.
   *
   * The pair below outlives the error on purpose: it is what keeps the focused
   * button mounted through its own retry. What it must not outlive is the
   * subject. One component serves every `/projects/:projectId/documents/:id`,
   * so moving between two records is a prop change, not a remount: a failed
   * export on document 41 whose Try again was in flight carried "The document
   * was busy" — and the callback that re-sends 41's request — onto document 42,
   * where the hook's own held subject had already been cleared.
   *
   * Unset means "this notice is only ever about one thing", which is true of
   * every surface that is itself remounted per record (a dialog) or mounted
   * once per screen (the W5 panels).
   */
  identity?: string;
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
export function WriteNotice({ error, onRetry, pending = false, readOnly = false, describe = deliveryMessage, identity }: WriteNoticeProps) {
  const detail = describe(error);
  /**
   * The retry this notice itself started.
   *
   * Pressing Try again clears the write's error, which empties this notice —
   * and the element deleted is the one the keyboard is on. Inside a dialog that
   * drops focus outside the trap entirely, mid-save. So the notice holds its
   * last message while *its own* retry is in flight (a local flag, not the
   * write's `pending`, or another control's write would redisplay a stale
   * message here) and keeps the button mounted, focusable and `aria-disabled`,
   * with the handler refusing the repeat.
   */
  const [retrying, setRetrying] = useState(false);
  /**
   * The message **and the callback that sent it**.
   *
   * Holding only the message was half the fix. A caller picks which of two
   * writes to re-send by asking which one is carrying an error — and that is
   * the very thing the retry clears, so one render later `onRetry` is the
   * *other* write's retry, or `undefined`. Undefined unmounts the focused
   * button; the other write is worse than that (an icon upload's Try again
   * became the icon's delete). So the pair is held together, and the retry in
   * flight keeps running the callback it was started with.
   */
  const held = useRef<{ detail: DeliveryMessage; retry: WriteNoticeProps["onRetry"] } | null>(null);
  /**
   * The identity that pair belongs to.
   *
   * Dropped during the render that first sees a new one (React's documented
   * "adjust state while rendering" — never an effect, so nothing is committed
   * holding the old record's sentence against the new one). The screen resets
   * its own writes on the same render; this is the half of that reset that
   * lives in here, because `retrying` and the held pair are this component's
   * state and no caller can reach them. The retry already in flight still
   * settles — it is the request it always was — it simply has nowhere to
   * report, which is the same rule the binary read's generation keeps.
   */
  /**
   * Which retry `retrying` is about.
   *
   * Clearing the flag was only half of dropping the pair: the *completion* of
   * the retry started on the old record was still live, and it clears whatever
   * `retrying` it finds. Start A's retry, move to B, start B's retry, then let
   * A settle, and B's own message and Try again vanish under it — with the
   * keyboard on that button, focus parked on an empty notice, until B's own
   * answer brought them back.
   *
   * So the flag is raised per retry and lowered only by the retry that raised
   * it. Bumped on an identity change for the same reason the pair is dropped
   * there: the request already out is the request it always was, it simply has
   * nowhere to report any more.
   */
  const run = useRef(0);
  const [shownFor, setShownFor] = useState(identity);
  if (shownFor !== identity) {
    setShownFor(identity);
    held.current = null;
    run.current += 1;
    setRetrying(false);
  }
  if (detail) held.current = { detail, retry: onRetry };
  const message = detail ?? (retrying ? held.current?.detail ?? null : null);
  const retry = detail ? onRetry : retrying ? held.current?.retry : undefined;

  const again = () => {
    if (retrying || pending || readOnly || !retry) return;
    const mine = (run.current += 1);
    setRetrying(true);
    void Promise.resolve(retry()).finally(() => {
      if (run.current === mine) setRetrying(false);
    });
  };

  /**
   * Where the keyboard stands once the retry it was on has finished.
   *
   * The button really does go then — the write landed, there is nothing left to
   * retry — and where this notice sits on a panel rather than in a dialog,
   * nothing takes its place, so focus falls to `<body>`. This host is mounted
   * in every state, so it can hold it: only from `<body>`, so a visitor who
   * moved on keeps their place. In a dialog the notice unmounts with the
   * dialog, so this never runs there and `Dialog`'s own return-to-trigger is
   * what answers.
   */
  const host = useRef<HTMLDivElement | null>(null);
  const wasShowing = useRef(false);
  const wasOffering = useRef(false);
  const showing = message !== null;
  /**
   * Whether the retry control is drawn at all.
   *
   * `retry` is the held pair's callback, so it is defined for the length of a
   * retry this notice started — which is what keeps the focused button mounted
   * through its own request. What it must **not** survive is the callback going
   * away: a surface that draws no control for this request (the compact shell
   * and an export, §5.8/D10) or an action the server withdrew has to leave the
   * button out of the DOM, not merely refuse the press, and `retrying` alone
   * kept it keyboard-reachable through exactly that transition.
   */
  const offering = message !== null && message.retryable && Boolean(retry) && !readOnly;
  useEffect(() => {
    // The button can go while the message stays — its action was withdrawn, or
    // the window narrowed onto a shell that renders no control for it — and the
    // element deleted is the one the keyboard was on either way.
    const went = (wasShowing.current && !showing) || (wasOffering.current && !offering);
    wasShowing.current = showing;
    wasOffering.current = offering;
    if (!went) return;
    if (document.activeElement !== document.body) return;
    host.current?.focus();
  }, [showing, offering]);

  return (
    <div
      className="delivery-notice"
      role="status"
      data-empty={message ? undefined : "true"}
      ref={host}
      tabIndex={-1}
    >
      {message ? (
        <>
          <p className="delivery-notice__message">{message.message}</p>
          {message.hint ? <p className="support">{message.hint}</p> : null}
          {Object.entries(message.fields).map(([field, text]) => (
            <p className="support" key={field}>{field}: {text}</p>
          ))}
          {/* The held pair is what keeps this mounted through its own request:
              `retry` stays defined for the length of the retry it started, so
              the keyboard keeps its button. It is not kept on `retrying`
              alone — a callback that has become unavailable is a control this
              surface may not draw, and the effect above hands the focus back. */}
          {offering ? (
            <button
              type="button"
              className="action action--quiet"
              aria-disabled={pending || retrying ? true : undefined}
              onClick={again}
            >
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
