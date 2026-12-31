/**
 * What happened to a write whose screen the person has already left.
 *
 * Nothing aborts a write, and a retry somebody started survives the navigation
 * that follows it on purpose — the request it re-sends is about the record it
 * was minted for, with that record's `If-Match` and `Idempotency-Key`, and
 * `w5ui-floor-navigation.test.tsx` pins that it still completes. What may not
 * survive is the *report*: a sentence about project 41, or a "Try again" that
 * would re-send 41's request, is not something project 42's screen may show or
 * offer. `useDeliveryWrite` therefore publishes such a failure here instead of
 * into its own state, and this region — mounted once, in the shell, above every
 * delivery screen — is where it is read.
 *
 * Non-blocking by construction: it is a `role="status"` in the content column
 * with one control, Dismiss. There is deliberately no retry.
 *
 * It lives in `app/` rather than in the delivery folder because the shell is the
 * one component that is on *every* screen, which is what makes "the screen the
 * person is on now" true whichever screen that is. `deliveryMessage` is imported
 * from the copy table directly rather than through the delivery barrel, so the
 * shell does not pull the delivery stylesheets in behind it.
 */
import { deliveryMessage } from "../components/delivery/shared/errors";
import { useDismissOutlivedWrite, useOutlivedWrites } from "../lib/deliveryApi";

import "./outlived.css";

/**
 * When the area's table has no words for this refusal.
 *
 * `deliveryMessage` answers `null` only for a non-error, which cannot reach
 * here — a published failure is always an `ApiError`. The fallback is kept
 * anyway, and says the one thing that is certainly true, because a notice that
 * rendered an empty sentence would be the silent failure this exists to stop.
 */
const UNNAMED = "That change could not be saved.";

export function OutlivedWriteNotices() {
  const notices = useOutlivedWrites();
  const dismiss = useDismissOutlivedWrite();
  return (
    /* Mounted in every state with only its contents conditional: a `role="status"`
       that appears together with its text is not a live region, because the text
       arrives with the node. Empty, it leaves the layout so the content column
       keeps no track for it. */
    <div
      className="outlived"
      role="status"
      /* Named, because a screen has other live regions (a read's own state host,
         each panel's write notice) and a screen reader landing here should hear
         what this one is for before it hears the record's title. */
      aria-label="Changes that could not be saved"
      data-empty={notices.length === 0 ? "true" : undefined}
    >
      {notices.map((notice) => {
        const detail = (notice.describe ?? deliveryMessage)(notice.error);
        return (
          <div className="outlived__item" key={notice.id}>
            <p className="outlived__message">
              {/* The record, as its own screen named it. Plain text: a title is
                  whatever the person typed, and it is rendered as the characters
                  they typed. */}
              <span className="outlived__record">{notice.label}</span>
              <span>{detail?.message ?? UNNAMED}</span>
            </p>
            {/* Why there is nothing to press, which is a different fact in each
                of the two cases this region serves — see `OutlivedWrite.why`.
                A refused write is reported here *while the person is still on
                the record*, because the re-read it sets off is about to take
                the control away and, with it, any notice drawn inside a dialog.
                Telling them they had left would be false.

                The second sentence of the refused case is a claim about the
                controls beside it, so it waits for the read that makes it true:
                `reread` is published as "pending" and raised when the
                invalidation settles. Said too early it was the wrong half of
                this region's whole purpose — a notice claiming the controls were
                current, over a screen still drawing the control that had just
                been refused. */}
            {notice.why === "refused" ? (
              <p className="outlived__hint">
                {/* The area's own hint, where its table has one. §11 row 8's is
                    the only thing a person can act on about that refusal, and
                    it would have been lost in the move out of the dialog. Only
                    here: a `"left"` notice's hint is about pressing the control
                    again, which is what another record's screen may not
                    invite. */}
                {detail?.hint ? `${detail.hint} ` : null}
                There is nothing to try again here — the server will answer the same way.{" "}
                {notice.reread === "done"
                  ? "This record has been re-read, so the controls now show what you may still do."
                  : "The record is being re-read, so the controls may still change."}
              </p>
            ) : (
              <p className="outlived__hint">
                You have since left that record, so there is nothing to try again here. Open it to try the change once more.
              </p>
            )}
            <button
              type="button"
              className="action action--quiet action--small"
              onClick={() => dismiss(notice.id)}
            >
              Dismiss
            </button>
          </div>
        );
      })}
    </div>
  );
}
