/**
 * An edit draft, pinned to the version it opened on.
 *
 * Every delivery edit dialog holds two things: the field values a person is
 * typing, and the `version` its `If-Match` names. Those two have to be *one*
 * fact about one moment, and before this they were not: the fields were seeded
 * once when the dialog opened, while the version was read out of the live record
 * on every render. A background refetch — a tab switch runs one, and so does
 * every write on the screen — then advanced the version under an open draft
 * while the fields stayed as they were. Saving sent the old fields under the
 * *new* version, so the server had no reason to refuse: a concurrent editor's
 * change was overwritten with `200 OK` where a 412 was the correct answer.
 *
 * So the version is pinned when the draft opens and stays pinned. A record that
 * moves past it is a conflict the person is told about — before they press Save,
 * and again by the server's own 412 if they press anyway — and the only thing
 * that re-pins it is `reload()`, which re-seeds the fields from the same record
 * in the same breath. Fields and version move together or not at all.
 *
 * Decision dialogs (Accept, Reopen, the scope reason) deliberately do **not**
 * use this: they hold no copy of a server field, only new text, so there is
 * nothing for a newer version to overwrite, and reading the live version is what
 * lets a second press after a 412 succeed.
 *
 * One version is *not* somebody else's: the one this app wrote itself, a moment
 * ago. A landed save invalidates the read rather than patching it, so for the
 * length of the refetch the cached record is one version behind the server — and
 * a draft opened in that window used to pin the version its own save had
 * replaced, then be refused with a 412 nobody else caused. `floor` is the newest
 * version the app knows the record reached (`useVersionFloor`): a record older
 * than that is one there is no honest moment to read, so the draft **waits** for
 * the refetch rather than seeding from it. Which keeps the rule intact — fields
 * and version come from one record, or the draft has neither yet.
 */
import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";

export interface PinnedDraft<S> {
  /** The field values being edited. */
  fields: S;
  setFields: Dispatch<SetStateAction<S>>;
  /**
   * The version this draft's writes name in `If-Match` — the one the record was
   * at when the draft opened, not the one it is at now.
   */
  version: number | null;
  /** The live record has moved past the version this draft is pinned to. */
  behind: boolean;
  /**
   * There is nothing to edit yet: the record this app holds has been superseded
   * by a write it performed itself, and the refetch that will bring the new one
   * has not answered. `fields` are empty and `version` is `null` until it does,
   * so a surface showing this must state it and send nothing.
   */
  waiting: boolean;
  /** Where the record is now, when the draft is behind it. */
  liveVersion: number | null;
  /** Re-seed the fields from the live record and re-pin the version to it. */
  reload: () => void;
}

export interface PinnedDraftOptions<S, R> {
  /**
   * Which record this draft is about; `null` when there is no draft open. A
   * change opens a new draft, which seeds its fields and pins its version again.
   */
  identity: string | number | null;
  /** The record as the live read holds it right now, or `null`. */
  record: R | null;
  /** The field values a fresh draft starts from. */
  seed: (record: R | null) => S;
  /** The version the route this draft writes to guards. */
  versionOf: (record: R) => number | null;
  /**
   * The newest version this app knows the record has reached — `null` when it
   * has written nothing. From `useVersionFloor(guardKeys.…)`, whose key names
   * the object this draft's `If-Match` guards.
   *
   * Required rather than optional: every draft is reopenable right after its
   * own save, so every draft has this window, and an option a surface can
   * forget is one some surface will.
   */
  floor: number | null;
}

interface Pin<S> {
  key: string | number | null;
  /** Was there a record to seed from? A draft opened over a read that had not
      answered yet is seeded — and pinned — when the record arrives, since a
      version nobody ever held cannot be the one a draft is behind. */
  seeded: boolean;
  fields: S;
  version: number | null;
}

export function usePinnedDraft<S, R>({
  identity,
  record,
  seed,
  versionOf,
  floor,
}: PinnedDraftOptions<S, R>): PinnedDraft<S> {
  /**
   * The record this app holds is older than a write this app has landed: its
   * fields are the ones that save replaced and its version is the one the
   * server moved past, so there is no moment here for a draft to be read from.
   * Treated exactly like a record that has not arrived yet, because that is
   * what it is — the refetch is out, and this copy is already history.
   */
  const superseded = record !== null && floor !== null && (versionOf(record) ?? 0) < floor;
  const usable = record !== null && !superseded;
  const open = (): Pin<S> => ({
    key: identity,
    seeded: usable,
    fields: seed(usable ? record : null),
    version: usable ? versionOf(record) : null,
  });
  const [pin, setPin] = useState<Pin<S>>(open);
  // A render-phase update, the way the screens already seed a dialog from the
  // row it was opened on: the value below is the new draft, so nothing renders
  // from the previous one even for a frame.
  const fresh = pin.key !== identity || (!pin.seeded && usable);
  const current = fresh ? open() : pin;
  if (fresh) setPin(current);

  /* `reload` is stable — a dialog's control must not be re-created mid-press —
     so what it reloads *from* is read through a ref at the moment it runs. */
  const latest = useRef({ identity, record, seed, versionOf, floor });
  latest.current = { identity, record, seed, versionOf, floor };
  const reload = useCallback(() => {
    const now = latest.current;
    // A superseded copy is no more loadable than an absent one: reloading from
    // it would pin a version the server has moved past under fields that are
    // not the ones it holds.
    const ready =
      now.record !== null && (now.floor === null || (now.versionOf(now.record) ?? 0) >= now.floor);
    setPin({
      key: now.identity,
      seeded: ready,
      fields: now.seed(ready ? now.record : null),
      version: ready ? now.versionOf(now.record as R) : null,
    });
  }, []);

  const setFields = useCallback<Dispatch<SetStateAction<S>>>((next) => {
    setPin((prev) => ({
      ...prev,
      fields: typeof next === "function" ? (next as (previous: S) => S)(prev.fields) : next,
    }));
  }, []);

  const liveVersion = record === null ? null : versionOf(record);
  /* Not `>`: a version that is merely *different* from the pinned one is not the
     version this draft was authorized against either. */
  const behind = current.version !== null && liveVersion !== null && liveVersion !== current.version;
  /* Only ever while this draft has *no* fields: a seeded draft is never
     re-seeded — that is the whole pin — so a write landing elsewhere cannot
     blank a form somebody is typing into. */
  const waiting = !current.seeded && superseded;

  return { fields: current.fields, setFields, version: current.version, behind, waiting, liveVersion, reload };
}

/**
 * "This record has moved on, and we are fetching where it moved to."
 *
 * What an edit surface shows in place of its fields while `PinnedDraft.waiting`
 * — one line of copy in one place, because all three dialogs are waiting for
 * the same thing for the same reason. Conditionally mounted and so not a live
 * region: it is the same kind of loading line the screens already render over a
 * read in flight, and the announcement that matters is the one the refusal or
 * the conflict notice makes.
 */
export function DraftWaiting() {
  return (
    <p className="support" role="status">
      Loading the latest version of this record…
    </p>
  );
}

export interface DraftConflictProps {
  /** `PinnedDraft.behind`. */
  behind: boolean;
  /** `PinnedDraft.liveVersion`. */
  liveVersion: number | null;
  /** `PinnedDraft.reload`. */
  onReload: () => void;
  /** A write is in flight: the reload would replace the fields it is sending. */
  pending?: boolean;
  /** The compact shell renders no write control, and a reload rewrites a draft. */
  readOnly?: boolean;
}

/**
 * "Somebody else changed this while you were typing."
 *
 * Shown from the pin itself rather than only after a 412, so the person finds
 * out before they press Save rather than from a refusal — and shown again after
 * one, because the refetch a 412 performs is what makes the draft behind.
 *
 * Always mounted, contents conditional: a `role="status"` that arrives with its
 * text is not reliably announced, and one that leaves the tree takes its own
 * announcement with it. The sheet takes it out of flow while empty so no gapped
 * grid parent pays a track for it.
 */
export function DraftConflict({ behind, liveVersion, onReload, pending = false, readOnly = false }: DraftConflictProps) {
  /**
   * Where the keyboard stands once the reload it was on has been pressed.
   *
   * The button goes with the message — there is nothing left to reload — and it
   * is the element the keyboard was on, so focus would fall to `<body>`, outside
   * an open dialog's trap. This host is mounted in every state, so it can hold
   * it: only from `<body>`, so a visitor who moved on keeps their place.
   */
  const host = useRef<HTMLDivElement | null>(null);
  const wasShowing = useRef(false);
  const showing = behind;
  useEffect(() => {
    const went = wasShowing.current && !showing;
    wasShowing.current = showing;
    if (!went) return;
    if (document.activeElement !== document.body) return;
    host.current?.focus();
  }, [showing]);

  return (
    <div
      className="delivery-draft-conflict"
      role="status"
      data-empty={showing ? undefined : "true"}
      ref={host}
      tabIndex={-1}
    >
      {showing ? (
        <>
          <p className="delivery-draft-conflict__text">
            Someone else changed this record while this form was open
            {liveVersion === null ? "" : ` — it is now at version ${liveVersion}`}. Saving what is here would be
            refused, because this form still holds the earlier version.
          </p>
          {/* The message stays on the compact shell — it is what happened — and
              the control goes with every other one, because replacing a draft
              is the first half of a write. */}
          {readOnly ? null : (
            <button
              type="button"
              className="action action--quiet"
              aria-disabled={pending ? true : undefined}
              onClick={() => { if (!pending) onReload(); }}
            >
              Load the latest version
            </button>
          )}
        </>
      ) : null}
    </div>
  );
}
