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
 *
 * That wait is bounded, and has to be: a form that never opens is a worse answer
 * than any version. `refresh` is the bound — what the read that would end the
 * wait is doing — and it ends the wait three ways:
 *
 * - **It answered, and the record is still behind the floor.** There is nothing
 *   left to wait for: a replica answering behind the write it is meant to
 *   reflect, a proxy's `ETag`, or a floor published under the wrong object's
 *   name would all wait for good. The draft opens on the newest record there
 *   is; if the server really has moved on it answers 412, and the conflict
 *   notice offers a reload — the person is told, and can act.
 * - **It failed.** Nothing is coming, and falling back to a record this app
 *   knows is stale would hide that. The draft says so and offers Try again.
 * - **It never came back at all.** `DRAFT_WAIT_LIMIT_MS` bounds the spinner
 *   whatever the read is doing — a hung connection, or an offline browser
 *   holding the request back with no idea when it will send it — and ends in
 *   the same Try again, which asks again the moment there is a connection.
 */
import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";

/**
 * How long a draft waits for a record its own write moved past before it says
 * something has gone wrong.
 *
 * Shorter than the read's own 15s deadline on purpose: a spinner in a dialog
 * that cannot be closed into anything useful is the one place in this app where
 * waiting costs the person the most, and the fallback — Try again — loses
 * nothing. A read that answers inside the window is the normal case, which is a
 * single round trip.
 */
export const DRAFT_WAIT_LIMIT_MS = 4_000;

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
  /**
   * And it is not coming on its own: the read that would have ended the wait
   * failed, or never answered inside `DRAFT_WAIT_LIMIT_MS`. Still `waiting` —
   * there are no fields and no version — but the surface owes the person an
   * error and a Try again rather than a spinner. `DraftWaiting` renders both.
   */
  stalled: boolean;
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
  /**
   * What the read that would end the wait above is doing — from
   * `draftRefresh(query)` on the query `record` comes out of.
   *
   * Required for the same reason `floor` is: a surface that forgot would be one
   * that can hang. The hook reads `pending` and `failed`; `retry` is for the
   * `DraftWaiting` the surface renders.
   */
  refresh: DraftRefresh;
}

/**
 * The read a draft's wait is bounded by, as one value.
 *
 * One option rather than three, and built by `draftRefresh` rather than by hand,
 * because half of it is no bound at all: a surface that passed `pending` and
 * forgot `failed` would spin through a failed refetch, and one that forgot
 * `retry` would leave the person nothing to press.
 */
export interface DraftRefresh {
  /**
   * A read that could answer with the newer record is out — on the wire, or
   * waiting for a connection to put it there.
   *
   * The second half is not a detail. React Query has two axes: a query is
   * `pending`/`success`/`error` *and* `fetching`/`paused`/`idle`, and with the
   * default `networkMode` a refetch started while the browser is offline is
   * **paused** — no request, no error, and `isFetching === false`. Read through
   * `isFetching` alone that is indistinguishable from "the read answered", so
   * the draft would open on the record its own save replaced, pin the version
   * that save moved past, and be refused with a 412 nobody else caused the
   * moment the connection came back.
   */
  pending: boolean;
  /** The last read failed, and nothing newer has answered since. */
  failed: boolean;
  /**
   * Ask again — what Try again does.
   *
   * It hands back the read's own promise where it has one, so the control can
   * stay mounted and `aria-disabled` for exactly as long as *that* ask is out.
   * React Query's `refetch` also replaces the request in flight rather than
   * joining it (`cancelRefetch` is its default), which is what makes Try again
   * mean something while the read it is retrying has merely gone quiet.
   */
  retry: () => unknown;
}

/**
 * `DraftRefresh` from a delivery read: the three facts, off the one query.
 *
 * `fetchStatus` rather than `isFetching`, because `isFetching` is only its
 * `"fetching"` member: a read the browser is holding back for want of a
 * connection is `"paused"`, which is every bit as much "no answer yet" as a
 * request in flight — see `DraftRefresh.pending`. `"idle"` is the only value
 * that means nothing is coming.
 */
export function draftRefresh(query: {
  fetchStatus: "fetching" | "paused" | "idle";
  error: unknown;
  refetch: () => unknown;
}): DraftRefresh {
  return {
    pending: query.fetchStatus !== "idle",
    failed: query.error !== null && query.error !== undefined,
    retry: () => query.refetch(),
  };
}

/** Is there a record here for a draft to be read from, and if not, why not? */
export type WaitState = "ready" | "waiting" | "stalled";

/**
 * `record` is behind a write this app has landed, or it is not.
 *
 * Split out of the hook because `reload()` asks the same question at the moment
 * it runs, off a ref, and the two answers have to be the same answer.
 */
function waitStateOf<R>(
  record: R | null,
  floor: number | null,
  versionOf: (record: R) => number | null,
  refresh: { pending: boolean; failed: boolean },
  expired: boolean,
): WaitState {
  const behind = record !== null && floor !== null && (versionOf(record) ?? 0) < floor;
  if (!behind) return "ready";
  /* The read failed, and nothing newer has answered: nothing is coming unless
     somebody asks again. Checked before `pending` so the message and its Try
     again are *held* while the retry they started is out — that button is the
     element the keyboard is on, and taking it away mid-press drops focus out of
     an open dialog. React Query keeps `error` beside the data it already has,
     which is what makes the hold possible. */
  if (refresh.failed) return "stalled";
  // An answer is on its way, and this copy is history until it lands — unless it
  // has been on its way for longer than any answer takes.
  if (refresh.pending) return expired ? "stalled" : "waiting";
  // It answered, and the record is *still* behind the floor. Then this is the
  // newest record there is, and offering it — 412 and all — beats an editor
  // that never opens.
  return "ready";
}

export interface SupersededWaitOptions<R> {
  /** The record as the live read holds it right now, or `null`. */
  record: R | null;
  /** `useVersionFloor(guardKeys.…)` — the newest version this app has written. */
  floor: number | null;
  /** The version the route these controls write to guards. */
  versionOf: (record: R) => number | null;
  /** `draftRefresh(query)` on the read `record` comes out of. */
  refresh: DraftRefresh;
}

/**
 * "The record on screen is one this app's own write has already moved past."
 *
 * The question `usePinnedDraft` asks about a *draft*, asked on its own — because
 * a surface can be in that window without holding any draft at all. The W6
 * documents record is exactly that surface: it has no edit form (there is no
 * route in plan §5.3 that replaces a field, so nothing seeds from the server),
 * yet every one of its writes names `If-Match` off the live record — so a
 * decision landing at version 4 while the cached document still reads 3 would
 * make the very next press send a validator its own write replaced, and collect
 * a 412 nobody else caused.
 *
 * Same three exits as the draft's, for the same reasons: the read failed, it
 * never came back inside `DRAFT_WAIT_LIMIT_MS`, or it answered and the record is
 * *still* behind — which is the newest record there is, so the controls come
 * back and the server's own 412 is the authority if it really has moved on.
 */
export function useSupersededWait<R>({
  record,
  floor,
  versionOf,
  refresh,
}: SupersededWaitOptions<R>): { wait: WaitState; waiting: boolean; stalled: boolean; expired: boolean } {
  const [expired, setExpired] = useState(false);
  const behindFloor = record !== null && floor !== null && (versionOf(record) ?? 0) < floor;
  const armed = behindFloor && refresh.pending;
  useEffect(() => {
    if (!armed) {
      setExpired(false);
      return;
    }
    setExpired(false);
    const timer = setTimeout(() => setExpired(true), DRAFT_WAIT_LIMIT_MS);
    return () => clearTimeout(timer);
  }, [armed]);
  const wait = waitStateOf(record, floor, versionOf, refresh, expired);
  return { wait, waiting: wait !== "ready", stalled: wait === "stalled", expired };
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
  refresh,
}: PinnedDraftOptions<S, R>): PinnedDraft<S> {
  /**
   * The record this app holds is older than a write this app has landed: its
   * fields are the ones that save replaced and its version is the one the
   * server moved past, so there is no moment here for a draft to be read from.
   * Treated exactly like a record that has not arrived yet, because that is
   * what it is — the refetch is out, and this copy is already history. See
   * `waitStateOf` for the three ways that wait ends, and `useSupersededWait`,
   * which is this same question asked by a surface that holds no draft. The
   * timer it owns (`expired`) is read back below because `reload()` asks the
   * question again, off a ref, and the two answers have to be one answer.
   */
  const { wait, expired } = useSupersededWait({ record, floor, versionOf, refresh });
  const superseded = wait !== "ready";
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
  const latest = useRef({ identity, record, seed, versionOf, floor, refresh, expired });
  latest.current = { identity, record, seed, versionOf, floor, refresh, expired };
  const reload = useCallback(() => {
    const now = latest.current;
    // A superseded copy is no more loadable than an absent one: reloading from
    // it would pin a version the server has moved past under fields that are
    // not the ones it holds. Unless the wait is over — then it is simply the
    // record, by exactly the same reasoning the seeding above uses.
    const ready =
      now.record !== null &&
      waitStateOf(now.record, now.floor, now.versionOf, now.refresh, now.expired) === "ready";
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

  return {
    fields: current.fields,
    setFields,
    version: current.version,
    behind,
    waiting,
    stalled: waiting && wait === "stalled",
    liveVersion,
    reload,
  };
}

export interface DraftWaitingProps {
  /** `PinnedDraft.waiting`. */
  waiting: boolean;
  /** `PinnedDraft.stalled` — the wait ended with no newer record. */
  stalled: boolean;
  /** `DraftRefresh.retry`. */
  onRetry: () => unknown;
}

/**
 * "This record has moved on, and we are fetching where it moved to" — and, when
 * that fetch does not come back, what the person can do about it.
 *
 * What an edit surface shows in place of its fields while `PinnedDraft.waiting`:
 * one line of copy in one place, because all three dialogs are waiting for the
 * same thing for the same reason, and one Try again, because all three stall for
 * the same reason too.
 *
 * Always mounted, contents conditional, for the reason `DraftConflict` is: a
 * `role="status"` that arrives with its text is not reliably announced, and the
 * Try again button is the element the keyboard is on when the record finally
 * lands — so this host catches the focus that would otherwise fall to `<body>`,
 * outside an open dialog's trap. The sheet takes it out of flow while empty so
 * no gapped grid parent pays a track for it.
 */
export function DraftWaiting({ waiting, stalled, onRetry }: DraftWaitingProps) {
  const host = useRef<HTMLDivElement | null>(null);
  const wasShowing = useRef(false);
  const showing = waiting;
  useEffect(() => {
    const went = wasShowing.current && !showing;
    wasShowing.current = showing;
    if (!went) return;
    if (document.activeElement !== document.body) return;
    host.current?.focus();
  }, [showing]);

  /**
   * An ask of this person's own is out — not "a read is out".
   *
   * The two are not the same, and taking the second for the first is what made
   * the timeout branch useless: the read `DRAFT_WAIT_LIMIT_MS` gives up on is
   * still in flight when the message appears, so a control disabled by
   * `refresh.pending` was born refusing every press. What a press is owed is
   * that *their* ask has not come back yet, which is the retry's own promise —
   * and React Query's `refetch` replaces the quiet request rather than joining
   * it, so the press really is a new ask.
   */
  const [retrying, setRetrying] = useState(false);
  const retry = () => {
    if (retrying) return;
    setRetrying(true);
    void Promise.resolve(onRetry()).finally(() => setRetrying(false));
  };

  return (
    <div
      className="delivery-draft-wait"
      role="status"
      data-empty={showing ? undefined : "true"}
      ref={host}
      tabIndex={-1}
    >
      {!showing ? null : stalled ? (
        <>
          <p className="delivery-draft-wait__text">
            The latest version of this record could not be loaded, so there is nothing to edit here yet.
          </p>
          {/* Kept mounted while the read it started is out — pressing it is
              what makes it the focused element, and taking it away mid-press
              drops the keyboard out of the dialog. */}
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={retrying ? true : undefined}
            onClick={retry}
          >
            Try again
          </button>
        </>
      ) : (
        <p className="support">Loading the latest version of this record…</p>
      )}
    </div>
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
