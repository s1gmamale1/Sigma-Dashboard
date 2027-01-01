/**
 * Every `DeliveryErrorCode` is a sentence, and the W6 codes are the *same*
 * sentence everywhere.
 *
 * `REASONS` (`delivery/shared/errors`) is typed `Record<DeliveryErrorCode,
 * string>`, so the compiler already refuses a build that forgets a code — which
 * is exactly what commit 80aade6 caught when it widened the generated union with
 * the eighteen W6 document codes. Two things that type cannot say, and these
 * cases do:
 *
 * 1. **A key is not the same thing as copy.** `""`, `"   "` or the code's own
 *    name all satisfy `string`, and `reasonText` falls back to the raw code for
 *    anything it does not know — so an entry spelled `DOCUMENT_ARCHIVED:
 *    "DOCUMENT_ARCHIVED"` would type-check and still put a shouting identifier
 *    in front of a person. Walking the table's own keys is how a test reads a
 *    type: because the `Record` forces every union member to be present, the
 *    object's runtime keys *are* the union.
 * 2. **The documents tab and the shared controls say one thing per code.** The
 *    W6 entries are built from §11's table (`delivery/documents/copy`) rather
 *    than written again; this pins that, so a later edit to either side cannot
 *    leave two wordings of one refusal in the product.
 */
import { describe, expect, it } from "vitest";

import { REASONS, reasonText } from "../components/delivery/shared/errors";
import { documentReasonText } from "../components/delivery/documents/errors";
import { W6_DELIVERY_CODES } from "../components/delivery/documents/copy";
import { DELIVERY_CODE_TABLE } from "../lib/deliveryApi";
import type { DeliveryErrorCode } from "../lib/deliveryApi";

describe("delivery reason copy", () => {
  const codes = Object.keys(REASONS) as DeliveryErrorCode[];

  it("covers the whole contract union", () => {
    // The annotation is the assertion: a code the contract adds without an entry
    // here stops this assignment compiling, which is how the gate fails again.
    const covered: Record<DeliveryErrorCode, string> = REASONS;
    /* Against the *other* exhaustive table, not against itself.
       `Object.keys(covered)).toHaveLength(codes.length)` was the same array
       measured twice — true of an empty table and of a table missing half the
       union alike. `DELIVERY_CODE_TABLE` (`lib/deliveryApi`) is annotated
       `Record<DeliveryErrorCode, true>` in a different module, maintained by
       hand beside the classifier that reads it, so the two key sets agreeing is
       a fact about the contract rather than a restatement. Either table falling
       behind a contract bump already fails the typecheck; this is what catches
       a `satisfies`/cast that smuggles one past it. */
    expect(Object.keys(covered).sort()).toEqual(Object.keys(DELIVERY_CODE_TABLE).sort());
    // The W6 codes commit 80aade6 added are in it, by name.
    for (const code of W6_DELIVERY_CODES) expect(codes).toContain(code);
  });

  it.each(codes)("%s reads as a sentence, not as a code", (code) => {
    const text = reasonText(code);
    expect(text.trim()).not.toBe("");
    // `reasonText` answers with the raw code for anything it does not know, so
    // copy that equals its own key is the fallback wearing an entry's clothes.
    expect(text).not.toBe(code);
    expect(text).not.toMatch(/^[A-Z0-9_]+$/);
    expect(text.endsWith(".")).toBe(true);
    expect(text[0]).toBe(text[0]?.toUpperCase());
  });

  it("says nothing about a W6 code that the documents tab does not also say", () => {
    for (const code of W6_DELIVERY_CODES) {
      // Row 27 is the one W6 code with no §11 entry of its own: it is
      // `details.reason` that is the state there, so the documents tab resolves
      // it through the eleven reasons and `documentReasonText` has no sentence
      // for the bare code. The shared table still needs one — it only ever has
      // the code — so that umbrella sentence is the single exception.
      if (code === "DOCUMENT_REJECTED") {
        expect(documentReasonText(code)).toBe(code);
        expect(reasonText(code)).toBe("That file's contents were refused.");
        continue;
      }
      expect(reasonText(code)).toBe(documentReasonText(code));
    }
  });

  it("never carries the 'nothing was saved' tail, which is about a sent request", () => {
    for (const code of codes) {
      expect(reasonText(code)).not.toMatch(/, so nothing was (saved|stored|uploaded|added|changed|sent)\.$/);
    }
  });
});
