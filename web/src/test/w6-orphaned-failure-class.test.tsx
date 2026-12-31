/**
 * W6 UI — the orphaned-failure **class**, swept across every delivery write
 * surface (Raphael's spec).
 *
 * The defect class is one sentence: *a write failed, and the thing that was
 * going to say so left the screen.* It has been found one surface at a time for
 * six review rounds — a create whose only notice lived inside an always-mounted
 * dialog, a decision said in a confirmation the compact shell closed, an icon
 * upload reported inside a disclosure a refetch collapsed, a refusal published
 * into a tree React had already thrown away. Each round fixed the surface it was
 * reported on. This file asks the question of all of them at once, so a seventh
 * surface cannot be the next round's finding.
 *
 * For each write surface: force a failure, then take the notice host away by
 * every route the app actually has, and assert the failure is still readable and
 * still named.
 *
 * The four routes, and what they are in the code:
 *
 *  - **a closed dialog** — the person presses Cancel, or the dialog closes on a
 *    landed write beside it. The sentence was in the dialog.
 *  - **a permission withdrawn by a refetch** — `isActionLive` closes the dialog,
 *    or hides the disclosure, or removes the row's control. The refetch a failed
 *    write performs is the most likely place for this to arrive, so it is the
 *    *common* case rather than the exotic one.
 *  - **a component unmount / early return** — the host is not rendered at all.
 *    Three unmounts a *render* performs (`editing && live.update ?
 *    <EditTaskDialog/> : null` on the task record, `record ?
 *    <ProjectEditDialog/> : null` on the workspace shell, `if (!authorized)
 *    return null` in `AddMemberForm`) and, on **every** screen in the area, the
 *    one a navigation performs: leaving the tab, the record, the queue or the
 *    portfolio takes its hooks off the tree. That last one is a removal route in
 *    its own right even where walking to a *sibling record* is only a prop
 *    change — "one mounted component serves every `:projectId`" answers where
 *    the person goes *sideways*, and says nothing about where they go *out*. An
 *    unmount is also the one removal a generation cannot see, which is why
 *    `superseded()` folds a `mountedRef` in beside it.
 *  - **a route change** — one mounted component serves every `:projectId` and
 *    every `:taskId`, so walking to a sibling is a prop change; the write that
 *    is still out belongs to the record it named, not to the one on screen.
 *    Its answer goes to the shell's `OutlivedWriteNotices`.
 *
 * ## The matrix: every write hook × every removal route it has
 *
 * One row per **write hook** — per `useDeliveryWrite` call — not per screen and
 * not per permission. The hook is what carries an identity, a generation, a
 * `mountedRef`, a held subject and a name resolved as the request goes out, and
 * those are the things a removal is about; two writes on one surface share none
 * of them. Where one hook serves two *opposite* actions (`task.commit` /
 * `task.uncommit`, `document.archive` / `document.unarchive`,
 * `revision.approve` / `revision.reject`) the removal columns need one case for
 * the pair and the **withdrawal** column needs one each, because the intent is
 * what picks the action `authority` reads — `×2` marks those. The milestone
 * card's Close and Reopen are not such a pair: both directions are
 * `milestone.update`, one permission, so one withdrawal case covers them.
 *
 * `—` is an inapplicable cell and the reason is stated; every applicable cell
 * below has a case that presses it.
 *
 * | write hook (surface)                  | close | withdrawal | unmount | route | retry |
 * | ------------------------------------- | ----- | ---------- | ------- | ----- | ----- |
 * | milestone.update — editor save        | ✓     | ✓          | ✓       | ✓     | ✓     |
 * | milestone.create                      | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | milestone.update — card Close/Reopen   | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | milestone.delete — card               | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | task.accept — board                   | ✓     | ✓          | ✓       | ✓     | ✓     |
 * | task.reopen — board                   | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | task.create — board                   | ✓ ×2³ | ✓          | ✓       | ✓     | —⁵    |
 * | task.update — board card status       | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | task.submit — board card              | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | task.accept — task record             | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | task.reopen — task record             | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | task.submit — task record             | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | task.update — record editor           | ✓     | ✓⁴         | ✓       | ✓     | —⁵    |
 * | task.commit/uncommit — record         | ✓     | ✓ ×2²      | ✓       | ✓     | —⁵    |
 * | task.accept — reviews queue           | ✓     | ✓          | ✓       | —⁶    | —⁵    |
 * | task.reopen — reviews queue           | ✓     | ✓          | ✓       | —⁶    | —⁵    |
 * | task.commit/uncommit — scope editor   | ✓     | ✓ ×2²      | ✓       | ✓     | ✓     |
 * | scope.baseline_set — scope editor     | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | member.update — row                   | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | member.delete — row                   | —¹    | ✓          | ✓       | ✓     | —⁵    |
 * | member.add (G4)                       | —¹    | ✓⁷         | ✓       | ✓     | ✓⁷    |
 * | icon.delete                           | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | icon.upload                           | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | project.update                        | ✓ ×2  | ✓          | ✓       | ✓     | —⁵    |
 * | project.create                        | ✓     | ✓          | ✓       | —⁸    | —⁵    |
 * | document.create                       | ✓     | ✓          | ✓       | ✓     | ✓     |
 * | document.archive/unarchive — list row | —¹    | ✓ ×2²      | ✓       | ✓     | —⁵    |
 * | document.upload_revision — record     | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | revision.approve/reject — record      | ✓ ×2² | ✓ ×2²      | ✓ ×2²   | ✓ ×2² | —⁵    |
 * | revision.restore — record             | ✓     | ✓          | ✓       | ✓     | —⁵    |
 * | document.archive/unarchive — record   | —¹    | ✓ ×2²      | ✓       | ✓     | —⁵    |
 *
 * ¹ There is no dialog and so nothing to close: the press **is** the selection,
 *   made straight from the row or the action strip. Its notice is a sibling of
 *   the table.
 * ² `×2`: one hook, two opposite actions — see above. The decision hook is `×2`
 *   in all four columns rather than two, because which decision it is sits in
 *   its identity key (approve r3 → reject r3 is a *move*, which is what stops
 *   Reject inheriting Approve's sentence under a Try again that would re-send
 *   `{decision: "approved"}`), so each decision is its own episode and neither
 *   column may be read off the other.
 * ³ Two closures on `task.create`, because its `open` expression has two causes
 *   and only one of them is a permission: the compact-shell narrowing (the route
 *   this create was first reported on) and the person's own Cancel. The
 *   withdrawal beside them is the permission itself — `task.create` is read off
 *   the **project** record, so the refetch that withdraws it is the project's,
 *   not the board's.
 * ⁴ The record's editor is the one dialog a *render* unmounts (`editing &&
 *   live.update ? … : null`), so its withdrawal and that unmount are the same
 *   event. The unmount column here is the other one: leaving the record.
 * ⁵ A retry re-enters the same publish path as the press (`perform`), so the
 *   second failure is lost exactly where the first would be. It is exercised on
 *   four operations rather than all thirty-one — see below — and those four
 *   cover each of the three notice hosts the area has.
 * ⁶ The reviews queue is cross-project and has **no record in its route**, so
 *   there is no sibling to walk to and no identity that can move while the
 *   screen stays mounted. That is the empty *route* cell, and it is not the
 *   whole question: leaving the queue takes the screen off the tree, and both of
 *   its hooks press that cell.
 * ⁷ `AddMemberForm` early-returns `null` the moment `member.add` is withdrawn, so
 *   for this one hook the withdrawal and a *render's* unmount are the same event.
 *   Its notice used to be inside that return, which is what made every removal
 *   erase the sentence — G4, the gap Leo un-waived. The notice is a
 *   `WriteNoticeList` outside the branch now, so the withdrawal keeps the
 *   sentence and takes the Try again; the unmount cell below is the other one,
 *   leaving the overview, and the route cell is the walk to a sibling project,
 *   which this hook does have — the project is its identity now that the
 *   candidate is not. The candidate change, the key and the idempotent replay
 *   are `w6-g4-add-member-orphan.test.tsx`.
 * ⁸ `CreateProjectDialog` writes into the one collection this app has, so there
 *   is no second portfolio for its identity to move to and the *route* cell is
 *   empty. Leaving the portfolio with a create still out is a different removal,
 *   and it has its own case in the unmount cell.
 *
 * ## Retries are presses too
 *
 * A retry is the same write once more, and the second failure has the same place
 * to be lost: the first sweep contained no retry press at all. Four cases below
 * fail a write, press **Try again**, let that fail too, and only then take the
 * host away — the milestone dialog and the documents list through a withdrawal,
 * the board's Accept and the scope editor through Escape.
 *
 * "Let that fail too" is the part that has to be *made true* rather than assumed.
 * A notice holds its previous words for as long as its own retry is in flight —
 * that is what keeps the focused button mounted — so counting requests and then
 * finding the sentence already on screen cannot tell a second failure from a
 * re-send that never answered, and all four of these cases passed with the
 * second request left hanging. They go through `failARetry` now: the re-send is
 * held open by the test, its own control is checked to be refusing a repeat
 * while it is out, and it is settled as a **different** failure (a 408, which is
 * also an unknown outcome and so also stays outstanding, but says "the server
 * did not answer in time"). What each case then asserts survives the removal is
 * the *retry's* sentence, which the first attempt could not have produced.
 *
 * ## What the widened sweep found
 *
 * The **close** column, which the first sweep simulated rather than pressed, was
 * red on six surfaces: `ProjectEditDialog`, `CreateProjectDialog`, the milestone
 * create, both scope-editor writes, the documents create and all three document
 * record dialogs each called `reset()` in their close handler, which drops the
 * *outstanding outcome* along with the error — so the panel notice those screens
 * were given for exactly this purpose was handed an empty list. A 5xx leaves the
 * outcome unknown, so what was erased is "this may have landed". Closing a dialog
 * is not an answer to the write; those handlers now clear the selection only.
 *
 * The documents notices were also unnamed: a bare `WriteNotice` renders no subject
 * line, so a failed create was one sentence floating over a table of documents it
 * had nothing to do with, and a failed decision did not say which revision. Those
 * four panel notices are `WriteNoticeList`s now, drawn from `outstanding`, so they
 * carry the name their hook already resolved as the request went out.
 *
 * ## What the *completed* sweep found: nothing, and that is the claim
 *
 * Six cells were reasoned about rather than executed — the document record's
 * archive and unarchive (its fifth write, and the only one on that screen with no
 * dialog), the route change on the members panel, the icon panel and the document
 * record, and `task.create`'s withdrawal, which stood on the compact breakpoint.
 * They are cases now, and all six **pass against the surfaces as they were before
 * this unit** (`85cf420`, where 14 of the other cases are red). They are forward
 * guards, not red-then-green proof, and saying which is which is the point: the
 * value of a sweep is that the next surface cannot be the next round's finding,
 * which needs the cell to exist whether or not it was ever broken.
 *
 * ## And the ten cells the round after that completed
 *
 * The same reading, applied to the `—`s this table still carried. Three kinds:
 *
 *  - **Leaving a screen is a removal route too.** "No sibling record in the
 *    route" was taken as "no route cell", which answers the prop-change question
 *    and not the unmount one: a person who presses Accept on the reviews queue
 *    and then opens a project, or starts a project create and then leaves the
 *    portfolio, takes the hook off the tree. Both screens have their unmount case
 *    now — the reviews queue's and the portfolio's unmount cells.
 *  - **A shared mechanism is still two cells.** Seven cells read their result off
 *    the sibling operation above them — the board's and the record's Reopen, the
 *    record's scope change, the queue's Reopen, the icon upload, and the
 *    documents upload and restore withdrawals. The reasoning was right about
 *    today's code; it is not a property the next round preserves, and `offered`
 *    resolves a different action for each of the three documents dialogs. Each is
 *    a press now, and in this round's table each is a row of its own.
 *  - **A surface was missing outright.** The record's own **Submit for review**
 *    is a sixth write on that screen, pressed from its action row with no dialog
 *    — `task.submit` was in the table only as the *board card's* press, which is
 *    a different surface with a different notice host.
 *
 * All ten pass against the sources as this round found them (`24e3703`): forward
 * guards again, which is what a completed matrix is mostly made of.
 *
 * ## And the round that finished the counting
 *
 * The reading above was still applied one `—` at a time. Three rules replace it,
 * and between them they turned 71 cases into 123:
 *
 *  - **A row is a hook, not an operation.** Where two writes on one surface were
 *    "the same mechanism", they were two `useDeliveryWrite` calls with two
 *    identities, two held subjects and two resolved names — the baseline beside
 *    the scope editor's commit, the icon upload beside its removal, each of the
 *    document record's four writes beside its archive, both milestone card
 *    presses, both members-panel presses, four of the board's five writes and
 *    four of the record's five. Every one of them now presses its own route and
 *    unmount cell.
 *  - **Leaving is an unmount, everywhere.** The old table's `—¹` ("a dialog it keeps
 *    mounted; nothing unmounts it short of leaving the route, and leaving the
 *    route is a prop change") was true of a walk *sideways* and silent about a
 *    walk *out*. Going from Milestones to Work, or off a task record, or out of
 *    the Documents tab, takes the hooks off the tree — the one removal a
 *    generation cannot see. Every hook in the table now has that case.
 *  - **A direction is a permission.** One hook serving two opposite actions picks
 *    which one `authority` reads from the intent, so the withdrawal column owes
 *    each direction a case even though the removal columns do not. Three were
 *    missing and are now pressed: `task.commit` on the record, `task.uncommit` on
 *    the scope editor, and `document.unarchive` on a list row. `revision.reject`
 *    was absent from the table altogether.
 *
 * These pass against the sources as this round found them (`7a47751`) — forward
 * guards, like the last two rounds' cells. What they guard is proved by
 * disabling the two halves of `superseded()` one at a time, in a throwaway
 * working copy restored and sha-compared afterwards:
 *
 *  - drop the **generation** term (`generation !== generationRef.current`) and
 *    exactly the 28 route cases go red, each reporting "shell notices: (none)";
 *  - drop the **`mountedRef`** term and exactly the 31 unmount cases go red.
 *
 * Nothing else moves in either run, which is also how the two columns are told
 * apart. Under the older assertion the first of those breaks left three route
 * cases *passing* — the member-update, the icon removal and the documents
 * create — because the failure was filed into the panel notice of the screen
 * that had replaced the one it was pressed on, and "named somewhere on screen"
 * accepted it. That is review 4's second finding, and it is why
 * `outlivedInShell` exists.
 *
 * ## What "named" means here, and the three assertions
 *
 * Where a surface files **per-target** outcomes — every `WriteNoticeList`, and
 * the shell's outlived notice — the record's own name is drawn in the notice,
 * so `namedInNotice` asserts the sentence and the name are in the *same* host.
 * That is the form for a removal the screen **survives**: a closed dialog, a
 * withdrawn control. The panel notice beside them is the right answer, and so is
 * the shell's if a surface chose to publish there, so any of the three naming
 * hosts satisfies it.
 *
 * Where the notice is a single `WriteNotice` drawn **in place** on a screen that
 * is about one record (the task record's submit/update/scope lines, the document
 * record's archive), it renders no name of its own, by design: the region it
 * sits in is the record. Those cases use `namedInRegion`, which asserts the
 * sentence is inside that region and the region names the record. Saying so is
 * part of the finding: it is a weaker claim, and it is the honest one for that
 * shape.
 *
 * Where the removal takes the **host itself** away — every route change and
 * every unmount — neither of those will do, and `outlivedInShell` is the only
 * assertion used. "Somewhere on screen" is exactly what a broken build can still
 * satisfy: with the hook's generation comparison disabled, a failure pressed on
 * project 41 was simply filed into the panel notice of the screen now showing
 * project 42, and the route cases found their sentence there and passed. So the
 * strict form names the host (`.outlived__item`) and then asserts the two things
 * the new screen may **not** have — the sentence, which would be a stale local
 * outcome about a record this screen is not of, and a Try again, which would
 * re-send the other record's request under the other record's `If-Match`.
 *
 * ## The one case that used to fail
 *
 * `AddMemberForm` early-returned `null` the moment `member.add` was withdrawn,
 * and its notice was *inside* that return — so an add that failed was erased by
 * the same refetch that is most likely to report it. That was **G4**, carried
 * here as a single `it.fails` while the owner ruling on a fallback was pending.
 * Leo un-waived it, so the marker is an ordinary `it()` and three cells of that
 * row (withdrawal, unmount, route) are pressed like every other hook's. No
 * expected-failure marker is left anywhere under `src/test`.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here, and `matchMedia`
 * is the hook's answer rather than a measured viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord, ProjectDocuments } from "../components/delivery/documents";
import { AddMemberForm } from "../components/delivery/project/AddMemberForm";
import { IconPanel } from "../components/delivery/project/IconPanel";
import { MembersPanel } from "../components/delivery/project/Members";
import { ProjectEditDialog } from "../components/delivery/project/ProjectEditDialog";
import { ProjectMilestones, ProjectPortfolio } from "../components/delivery/project";
import { ScopeEditor } from "../components/delivery/project/ScopeEditor";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { isActionLive, useClearWhenWithdrawn } from "../components/delivery/shared";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  envelope,
  iconDetail,
  memberList,
  milestoneList,
  progressOut,
  projectActions,
  projectDetail,
  projectList,
  taskActions,
  taskDetail,
  taskList,
  unauthorized,
} from "./deliveryFixtures";
import {
  allowedDoc,
  collectionActions,
  documentActions,
  documentList,
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionList,
  unauthorizedDoc,
} from "./documentFixtures";
import type { ActionState, MemberCandidateList, MemberList } from "../lib/deliveryApi";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

/** 41 is "Academy Platform"; 42 is "Parent Portal", the sibling a walk lands on. */
const PROJECT = 41;
const SIBLING = 42;
const PROJECT_NAME = "Academy Platform";
const MILESTONE = 51;
const MILESTONE_TITLE = "Attendance rebuild";
/** What a panel notice calls that milestone's save: the project *and* the row. */
const MILESTONE_LABEL = `${PROJECT_NAME} — ${MILESTONE_TITLE}`;
/** An in-review card, so Accept is offered on it. */
const CARD = 303;
const CARD_TITLE = "Weekly summary export";
const CARD_LABEL = `${PROJECT_NAME} — ${CARD_TITLE}`;
const TASK = 301;
const TASK_TITLE = "Daily attendance marks";
const DOCUMENT = 41;
const DOCUMENT_TITLE = "Statement of work";
/** The document a walk out of 41's record lands on — `:documentId` is a prop. */
const SIBLING_DOCUMENT = 42;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const notFound = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });

/** A 5xx: not a refusal, so nothing is buried and the outcome stands. */
const busy = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });

/* A 408, which is also an *unknown* outcome and so also stays outstanding — but
   under its own sentence. The retry cases below answer the second request with
   one of these, so the sentence left on screen at the end can only have come
   from the re-send: with both failures answered alike, a notice that had simply
   kept the first attempt's words would read exactly the same. */
const timedOut = () => json(408, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Timed out" } });
const uploadTimedOut = () =>
  json(408, {
    data: null,
    meta: {},
    error: { code: "DOCUMENT_UPLOAD_TIMEOUT", message: "Upload timed out" },
  });

/** A write this test settles by hand, which is what "still out" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

/** The sentence `deliveryMessage` gives a 5xx. */
const UNCONFIRMED = /could not be confirmed/;
/** And the one it gives a 408 — the second failure in the retry cases. */
const TIMED_OUT = /did not answer in time/;
/** The documents vocabulary's row for the same answer (§11). */
const DOCUMENT_BUSY = /document was busy/;
/** Its row 10, the 408 a create's re-send is answered with below. */
const DOCUMENT_TIMEOUT = /did not finish uploading in time/;

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
let answerWrite: () => Response | Promise<Response>;
/* Each read as the *next* answer will have it: a case rewrites one and lets the
   write's own refetch (or an explicit invalidate) carry it to the screen. */
let projectRecords: Record<number, ReturnType<typeof projectDetail>> = {};
let milestoneRows = milestoneList();
let taskRows = taskList();
let taskRecords: Record<number, ReturnType<typeof taskDetail>> = {};
let members = memberList() as MemberList;
let projects = projectList();
let documents = documentList();
/* The record `DocumentRecord` reads, by id — one component serves every
   `:documentId`, so a walk needs a second record to land on, and an archive the
   server withdraws needs this read to be the one that answers again. */
let documentRecords: Record<number, ReturnType<typeof documentRead>> = {};
let revisions = revisionList();

const candidates = (): MemberCandidateList => ({
  items: [
    { user_id: 9, username: "nigora.t", display_name: "Nigora Tursunova", can_manage: false },
  ],
  total: 1,
});

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite();
  if (/\/projects\/\d+\/documents\/\d+\/revisions$/.test(path)) return json(200, envelope(revisions));
  const documentDetail = /\/projects\/\d+\/documents\/(\d+)$/.exec(path);
  if (documentDetail) {
    const record = documentRecords[Number(documentDetail[1])];
    if (!record) return notFound();
    return json(200, envelope(record, documentMeta()), { ETag: `"${record.version}"` });
  }
  if (/\/projects\/\d+\/documents$/.test(path)) return json(200, envelope(documents, documentMeta()));
  const detail = /\/projects\/\d+\/tasks\/(\d+)$/.exec(path);
  if (detail) {
    const record = taskRecords[Number(detail[1])];
    if (!record) return notFound();
    return json(200, envelope(record), { ETag: `"${record.version}"` });
  }
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(taskRows), { ETag: '"6"' });
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneRows));
  if (/\/projects\/\d+\/member-candidates$/.test(path)) return json(200, envelope(candidates()));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(members));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  // No icon bytes: the monogram stands in, as it does wherever object URLs are absent.
  if (/\/projects\/\d+\/icon$/.test(path)) return notFound();
  const project = /\/projects\/(\d+)$/.exec(path);
  if (project) {
    const record = projectRecords[Number(project[1])];
    if (!record) return notFound();
    return json(200, envelope(record), { ETag: `"${record.version}"` });
  }
  if (path.endsWith("/projects")) return json(200, envelope(projects));
  return notFound();
});

const writesSent = () => calls.filter((call) => call.method !== "GET");

/** A `matchMedia` whose listeners fire, so the compact breakpoint can move. */
function installMedia(width: number) {
  let current = width;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (text: string) => ({
    get matches() {
      return text.includes("860") && current <= 860;
    },
    media: text,
    onchange: null,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    addListener: (listener: () => void) => listeners.add(listener),
    removeListener: (listener: () => void) => listeners.delete(listener),
    dispatchEvent: () => false,
  }));
  return {
    resize(next: number) {
      current = next;
      act(() => {
        for (const listener of [...listeners]) listener();
      });
    },
  };
}

/** Every member row with both of its actions live, so a press is possible. */
const livingMembers = () =>
  memberList({
    items: memberList().items.map((row) => ({
      ...row,
      allowed_actions: { "member.update": allowed(), "member.delete": allowed() },
    })),
  }) as MemberList;

beforeEach(() => {
  calls = [];
  projectRecords = {
    [PROJECT]: projectDetail({ id: PROJECT, name: PROJECT_NAME }),
    [SIBLING]: projectDetail({ id: SIBLING, name: "Parent Portal" }),
  };
  milestoneRows = milestoneList();
  taskRows = taskList();
  taskRecords = {
    [TASK]: taskDetail({ id: TASK, title: TASK_TITLE }),
    302: taskDetail({ id: 302, title: "Chase state transitions" }),
  };
  members = livingMembers();
  projects = projectList();
  documents = documentList();
  documentRecords = {
    [DOCUMENT]: documentRead({ id: DOCUMENT, title: DOCUMENT_TITLE }),
    [SIBLING_DOCUMENT]: documentRead({ id: SIBLING_DOCUMENT, title: "Parent portal brief" }),
  };
  revisions = revisionList();
  answerWrite = busy;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia(1440);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
}

/** One screen, on its own route, with the shell's outlived notice above it. */
function mount(node: React.ReactNode, entry = `/projects/${PROJECT}`) {
  const queryClient = client();
  const view = render(
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          <OutlivedWriteNotices />
          {node}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client: queryClient };
}

/** Every read asks again — what a write's own `invalidate` does, without a write. */
async function refetch(queryClient: QueryClient) {
  await act(async () => {
    await queryClient.invalidateQueries();
  });
}

/* -------------------------------------------------------------------------- */
/* The two assertions                                                           */
/* -------------------------------------------------------------------------- */

/** Every host in this area that draws a write's outcome beside a record's name. */
const NAMING_HOSTS = ".delivery-notice, .delivery-work__notice, .outlived__item";

/**
 * The strict form: one notice holds the sentence **and** the record's name.
 *
 * Returns the host, so a case can go on to ask whether a re-send is offered in
 * it — which is a separate question (`canRetry` is this row's live authority).
 */
function namedInNotice(sentence: RegExp, name: string): HTMLElement {
  const found = screen.queryAllByText(sentence);
  if (found.length === 0) throw new Error(`nothing on screen says ${sentence}`);
  for (const node of found) {
    const host = node.closest(NAMING_HOSTS);
    if (host !== null && within(host as HTMLElement).queryByText(name) !== null) return host as HTMLElement;
  }
  throw new Error(
    `the failure is on screen but no notice names "${name}" — hosts seen: ${found
      .map((node) => node.closest(NAMING_HOSTS)?.className ?? "(none)")
      .join(", ")}`,
  );
}

/**
 * The weaker form, for a notice drawn in place on a screen that is about one
 * record: the sentence is inside that region, and the region names the record.
 */
function namedInRegion(role: string, regionName: string, sentence: RegExp, name: string): HTMLElement {
  /* `getAllByRole`, because a screen may hold several regions under one name —
     the Documents tab's panel and the shell's own section share "Documents" —
     and the one this is about is the one the sentence is actually in. */
  const regions = screen.getAllByRole(role, { name: regionName });
  const holding = regions.filter((region) => within(region).queryByText(sentence) !== null);
  if (holding.length === 0) {
    throw new Error(`no ${role} named "${regionName}" holds ${sentence}`);
  }
  const region = holding[0];
  expect(within(region).getAllByText(new RegExp(name)).length).toBeGreaterThan(0);
  return region;
}

/**
 * The third form, and the only one a **removal of the whole host** may use: the
 * failure is in the shell's own notice, under the record it was pressed on, and
 * the screen the person is looking at now says nothing about it.
 *
 * `namedInNotice` accepts any of the three naming hosts, which is right where
 * the screen survives the removal (a closed dialog, a withdrawn control — the
 * panel notice beside them is the answer) and wrong where it does not. With the
 * hook's generation comparison disabled, a failure pressed on project 41 was
 * simply filed into the panel notice of the screen now showing project 42 —
 * every route case still found its sentence *somewhere*, and three of them
 * passed with no shell notice at all. So this asserts `.outlived__item`
 * specifically, and then the two things the new screen may not have: the
 * sentence (a stale local outcome about a record it is not of) and a Try again
 * (a re-send of the other record's request, under the other record's `If-Match`
 * — which is why the shell's notice deliberately offers none).
 */
function outlivedInShell(sentence: RegExp, name: string): HTMLElement {
  const items = Array.from(document.body.querySelectorAll<HTMLElement>(".outlived__item"));
  const holding = items.filter(
    (item) => within(item).queryAllByText(sentence).length > 0 && within(item).queryAllByText(name).length > 0,
  );
  if (holding.length === 0) {
    throw new Error(
      `no .outlived__item says ${sentence} about "${name}" — shell notices: ${
        items.map((item) => JSON.stringify(item.textContent)).join(", ") || "(none)"
      }`,
    );
  }
  for (const node of screen.queryAllByText(sentence)) {
    expect(node.closest(".outlived__item")).not.toBeNull();
  }
  expect(screen.queryAllByRole("button", { name: "Try again" })).toHaveLength(0);
  return holding[0];
}

/* -------------------------------------------------------------------------- */
/* A retry, pressed and *answered*                                              */
/* -------------------------------------------------------------------------- */

/**
 * Press Try again inside `host`, hold the re-send open, then settle it as a
 * **different** failure.
 *
 * Counting requests and then finding the sentence already on screen does not
 * establish a second failure: the notice holds its previous words for exactly as
 * long as its own retry is in flight, by design (that is what keeps the focused
 * button mounted), so a re-send that never answers reads the same as one that
 * failed. Both of the retry cases this file first shipped passed with the second
 * request left hanging.
 *
 * So the re-send is proved three ways: its own control refuses a second press
 * while it is out, the answer is handed over by this test rather than by the
 * mock's standing reply, and the sentence that follows is one the *first*
 * attempt could not have produced. Only then is the host taken away.
 */
async function failARetry(
  user: ReturnType<typeof userEvent.setup>,
  host: HTMLElement,
  answer: () => Response,
  settled: RegExp,
) {
  const before = writesSent().length;
  const held = deferred<Response>();
  answerWrite = () => held.promise;
  const button = () => within(host).getByRole("button", { name: "Try again" });

  await user.click(button());
  await waitFor(() => expect(writesSent()).toHaveLength(before + 1));
  // The re-send is really out: its own button refuses a repeat while it is.
  expect(button()).toHaveAttribute("aria-disabled", "true");

  await act(async () => {
    held.settle(answer());
    await Promise.resolve();
  });

  // And it really answered, in words only the second failure has.
  await within(host).findByText(settled);
  await waitFor(() => expect(button()).not.toHaveAttribute("aria-disabled"));
  /* Whatever this surface asks next — the refetch an unknown outcome sets off
     carries no write — is answered the same way. */
  answerWrite = answer;
}

/* -------------------------------------------------------------------------- */
/* A removal that takes the host itself away                                    */
/* -------------------------------------------------------------------------- */

/**
 * Press a write, hold it open, **remove** the screen it was pressed on, and only
 * then answer the request.
 *
 * `host` is a function of whatever changes, so one helper expresses both
 * removals a delivery screen has:
 *
 *  - a **route change** — the host hands the same mounted component a different
 *    `:projectId` / `:taskId` / `:documentId`. A prop change, which the hook's
 *    `identity` sees, and which closes its generation.
 *  - an **unmount** — the host renders `null`: leaving the tab, the queue or the
 *    portfolio. That is the one removal a generation cannot see, which is why
 *    `superseded()` folds a `mountedRef` in beside it.
 *
 * Either way the answer belongs to the record the request named rather than to
 * whatever is on screen now, so the shell's `OutlivedWriteNotices` is the only
 * place it may be said — see `outlivedInShell`.
 */
async function afterRemoval<P>(
  host: (props: P) => React.ReactNode,
  entry: string,
  from: P,
  to: P,
  press: () => Promise<void>,
  answer: () => Response = busy,
) {
  const queryClient = client();
  const wrap = (props: P) => (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          <OutlivedWriteNotices />
          {host(props)}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
  const { rerender } = render(wrap(from));

  const held = deferred<Response>();
  answerWrite = () => held.promise;
  await press();
  await waitFor(() => expect(writesSent()).toHaveLength(1));

  rerender(wrap(to));
  await act(async () => {
    held.settle(answer());
    await Promise.resolve();
  });
}

/** `afterRemoval`'s unmount shape: the screen is there, and then it is not. */
const gone = (node: () => React.ReactNode) => (mounted: boolean) => (mounted ? node() : null);

/* ========================================================================== */
/* 1 — Milestones: the dialog's patch                                          */
/* ========================================================================== */

describe("Milestones — a save's failure outlives its editor", () => {
  const milestones = (projectId = PROJECT) =>
    mount(<ProjectMilestones projectId={projectId} />, `/projects/${projectId}/milestones`);

  /** Open 51's editor and fail its save. The sentence starts in the dialog. */
  async function failASave(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(MILESTONE_TITLE);
    const card = screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });
    await user.click(within(editor).getByRole("button", { name: "Save milestone" }));
    await within(editor).findByText(UNCONFIRMED);
    return editor;
  }

  it("keeps it when the person closes the dialog", async () => {
    const user = userEvent.setup();
    milestones();
    const editor = await failASave(user);

    await user.click(within(editor).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, MILESTONE_LABEL);
  });

  it("keeps it when a refetch withdraws the edit and closes the dialog", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = milestones();
    await failASave(user);

    milestoneRows = milestoneList({
      items: milestoneList().items.map((row) =>
        row.id === MILESTONE
          ? { ...row, allowed_actions: { ...row.allowed_actions, "milestone.update": unauthorized() } }
          : row,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const host = namedInNotice(UNCONFIRMED, MILESTONE_LABEL);
    // The sentence stays; the re-send goes with the action it would re-send.
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("reports it to the shell when the screen walks to another project", async () => {
    const user = userEvent.setup();
    const queryClient = client();
    const wrap = (projectId: number) => (
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}/milestones`]}>
            <OutlivedWriteNotices />
            <ProjectMilestones projectId={projectId} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(PROJECT));
    await screen.findByText(MILESTONE_TITLE);

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    const card = screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    // The walk is a prop change: one mounted screen serves every project.
    rerender(wrap(SIBLING));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    outlivedInShell(UNCONFIRMED, MILESTONE_LABEL);
  });

  /**
   * And the other removal this screen has: **leaving the tab**.
   *
   * The matrix read the unmount cell off the route one — "nothing unmounts this
   * dialog short of leaving the route, and leaving the route is a prop change" —
   * which is only true of a walk to a *sibling project*. Going to Work, or to
   * the overview, or to the reviews queue takes `ProjectMilestones` off the tree
   * altogether, and that is the removal a generation cannot see.
   */
  it("reports it to the shell when the person leaves the milestones tab", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      gone(() => <ProjectMilestones projectId={PROJECT} />),
      `/projects/${PROJECT}/milestones`,
      true,
      false,
      async () => {
        await screen.findByText(MILESTONE_TITLE);
        const card = screen.getByRole("article", { name: MILESTONE_TITLE });
        await user.click(within(card).getByRole("button", { name: "Edit" }));
        await user.click(
          within(await screen.findByRole("dialog")).getByRole("button", { name: "Save milestone" }),
        );
      },
    );

    outlivedInShell(UNCONFIRMED, MILESTONE_LABEL);
  });

  /**
   * A **retry** press, and the second failure.
   *
   * The first sweep pressed Try again nowhere, and a retry is where this defect
   * class was found twice over: the control lives in the notice, so the press
   * that re-sends the write is also the press whose answer has the furthest to
   * fall. Here the re-send fails again and *then* the withdrawal arrives — which
   * is the real order, since the refetch a 503 performs is what carries it.
   */
  it("keeps the second failure when a retry fails and the withdrawal follows", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = milestones();
    const editor = await failASave(user);

    await failARetry(user, editor, timedOut, TIMED_OUT);

    milestoneRows = milestoneList({
      items: milestoneList().items.map((row) =>
        row.id === MILESTONE
          ? { ...row, allowed_actions: { ...row.allowed_actions, "milestone.update": unauthorized() } }
          : row,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    /* The retry's own sentence, not the first attempt's: what outlives the
       editor is the answer to the last request the person actually made. */
    namedInNotice(TIMED_OUT, MILESTONE_LABEL);
  });
});

/* ========================================================================== */
/* 1b — Milestones: the create, and the two presses made straight from a card  */
/* ========================================================================== */

describe("Milestones — a create's failure outlives the same dialog", () => {
  const milestones = (projectId = PROJECT) =>
    mount(<ProjectMilestones projectId={projectId} />, `/projects/${projectId}/milestones`);

  /** Open New milestone and fail the create. The sentence starts in the dialog. */
  async function failACreate(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(MILESTONE_TITLE);
    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Chase column");
    await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps it when the person presses Cancel", async () => {
    const user = userEvent.setup();
    milestones();
    const dialog = await failACreate(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // A create has no row of its own: the collection it was creating into.
    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  it("keeps it when a refetch withdraws milestone.create and closes the dialog", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = milestones();
    await failACreate(user);

    projectRecords[PROJECT] = projectDetail({
      id: PROJECT,
      name: PROJECT_NAME,
      allowed_actions: projectActions({ "milestone.create": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  it("reports it to the shell when the screen walks to another project", async () => {
    const user = userEvent.setup();
    const queryClient = client();
    const wrap = (projectId: number) => (
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}/milestones`]}>
            <OutlivedWriteNotices />
            <ProjectMilestones projectId={projectId} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(PROJECT));
    await screen.findByText(MILESTONE_TITLE);

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Chase column");
    await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(SIBLING));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    outlivedInShell(UNCONFIRMED, PROJECT_NAME);
  });

  /** The create's own unmount: the tab left with the create still out. */
  it("reports it to the shell when the person leaves the milestones tab", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      gone(() => <ProjectMilestones projectId={PROJECT} />),
      `/projects/${PROJECT}/milestones`,
      true,
      false,
      async () => {
        await screen.findByText(MILESTONE_TITLE);
        await user.click(screen.getByRole("button", { name: "New milestone" }));
        const dialog = await screen.findByRole("dialog", { name: "New milestone" });
        await user.type(within(dialog).getByLabelText("Title"), "Chase column");
        await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));
      },
    );

    outlivedInShell(UNCONFIRMED, PROJECT_NAME);
  });
});

describe("Milestones — a card press's failure outlives the card's control", () => {
  /**
   * No dialog: Close and Delete are pressed straight from the card, so what
   * leaves is the **control**. Both go through hooks that sit above every card,
   * and the panel notice is a sibling of the card list, so it stays.
   */
  const withdrawRow = (action: "milestone.update" | "milestone.delete") => {
    milestoneRows = milestoneList({
      items: milestoneList().items.map((row) =>
        row.id === MILESTONE ? { ...row, allowed_actions: { ...row.allowed_actions, [action]: unauthorized() } } : row,
      ),
    });
  };

  it("keeps a Close's failure when the refetch withdraws milestone.update", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <ProjectMilestones projectId={PROJECT} />,
      `/projects/${PROJECT}/milestones`,
    );
    await screen.findByText(MILESTONE_TITLE);

    const card = screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card).getByRole("button", { name: "Close" }));
    await screen.findByText(UNCONFIRMED);

    withdrawRow("milestone.update");
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByRole("article", { name: MILESTONE_TITLE })).queryByRole("button", { name: "Close" }),
      ).toBeNull(),
    );

    namedInNotice(UNCONFIRMED, MILESTONE_LABEL);
  });

  it("keeps a Delete's failure when the refetch withdraws milestone.delete", async () => {
    const user = userEvent.setup();
    /* 52 is the row whose delete the fixture offers — 51's is `ineligible`
       (MILESTONE_NOT_EMPTY), which draws no control at all. */
    const DELETABLE = 52;
    const DELETABLE_TITLE = "Parent notifications";
    const { client: queryClient } = mount(
      <ProjectMilestones projectId={PROJECT} />,
      `/projects/${PROJECT}/milestones`,
    );
    await screen.findByText(DELETABLE_TITLE);

    const card = screen.getByRole("article", { name: DELETABLE_TITLE });
    await user.click(within(card).getByRole("button", { name: "Delete" }));
    await screen.findByText(UNCONFIRMED);

    milestoneRows = milestoneList({
      items: milestoneList().items.map((row) =>
        row.id === DELETABLE
          ? { ...row, allowed_actions: { ...row.allowed_actions, "milestone.delete": unauthorized() } }
          : row,
      ),
    });
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByRole("article", { name: DELETABLE_TITLE })).queryByRole("button", { name: "Delete" }),
      ).toBeNull(),
    );

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${DELETABLE_TITLE}`);
  });

  /**
   * The two card presses are **two hooks of their own**, each with its own held
   * subject and its own resolved name, so each owes a removal case rather than
   * reading one off the dialog's patch above. The matrix had both route cells as
   * `—³` ("a route change is one mechanism per component"): true of the code as
   * it stands, and not a property the next round preserves.
   */
  /* 52's row, whose delete the fixture offers — 51's is `ineligible`. */
  const DELETABLE_ROW = "Parent notifications";

  it("reports a Close to the shell when the screen walks to another project", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      (projectId: number) => <ProjectMilestones projectId={projectId} />,
      `/projects/${PROJECT}/milestones`,
      PROJECT,
      SIBLING,
      async () => {
        await screen.findByText(MILESTONE_TITLE);
        const card = screen.getByRole("article", { name: MILESTONE_TITLE });
        await user.click(within(card).getByRole("button", { name: "Close" }));
      },
    );

    outlivedInShell(UNCONFIRMED, MILESTONE_LABEL);
  });

  it("reports a Close to the shell when the person leaves the milestones tab", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      gone(() => <ProjectMilestones projectId={PROJECT} />),
      `/projects/${PROJECT}/milestones`,
      true,
      false,
      async () => {
        await screen.findByText(MILESTONE_TITLE);
        const card = screen.getByRole("article", { name: MILESTONE_TITLE });
        await user.click(within(card).getByRole("button", { name: "Close" }));
      },
    );

    outlivedInShell(UNCONFIRMED, MILESTONE_LABEL);
  });

  it("reports a Delete to the shell when the screen walks to another project", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      (projectId: number) => <ProjectMilestones projectId={projectId} />,
      `/projects/${PROJECT}/milestones`,
      PROJECT,
      SIBLING,
      async () => {
        await screen.findByText(DELETABLE_ROW);
        const card = screen.getByRole("article", { name: DELETABLE_ROW });
        await user.click(within(card).getByRole("button", { name: "Delete" }));
      },
    );

    outlivedInShell(UNCONFIRMED, `${PROJECT_NAME} — ${DELETABLE_ROW}`);
  });

  it("reports a Delete to the shell when the person leaves the milestones tab", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      gone(() => <ProjectMilestones projectId={PROJECT} />),
      `/projects/${PROJECT}/milestones`,
      true,
      false,
      async () => {
        await screen.findByText(DELETABLE_ROW);
        const card = screen.getByRole("article", { name: DELETABLE_ROW });
        await user.click(within(card).getByRole("button", { name: "Delete" }));
      },
    );

    outlivedInShell(UNCONFIRMED, `${PROJECT_NAME} — ${DELETABLE_ROW}`);
  });
});

/* ========================================================================== */
/* 2 — The work board: a decision and a create                                 */
/* ========================================================================== */

describe("The work board — a decision's failure outlives its confirmation", () => {
  it("keeps it when a refetch withdraws the decision and closes the dialog", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    const row = screen.getByText(CARD_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === CARD
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.accept": unauthorized() } }
          : task,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, CARD_LABEL);
  });

  it("keeps a create's failure when the compact shell closes the dialog", async () => {
    const user = userEvent.setup();
    const media = installMedia(1440);
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    await user.type(within(dialog).getByLabelText("Title"), "Chase column");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await within(dialog).findByText(UNCONFIRMED);

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // A create has no row of its own: the collection it was creating into.
    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  /** Open 303's Accept confirmation and fail the decision in it. */
  async function failAnAccept(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(CARD_TITLE);
    const row = screen.getByText(CARD_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps a decision's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    const dialog = await failAnAccept(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, CARD_LABEL);
  });

  it("keeps the second failure when a retry fails and Escape closes the dialog", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    const dialog = await failAnAccept(user);

    await failARetry(user, dialog, timedOut, TIMED_OUT);

    // Escape and the backdrop reach the same handler Cancel does.
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(TIMED_OUT, CARD_LABEL);
  });

  /* 304 is the accepted card, so Reopen is the decision offered on it. */
  const ACCEPTED = 304;
  const ACCEPTED_TITLE = "Student roster import";

  /** Open 304's Reopen confirmation and fail the decision in it. */
  async function failAReopen(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(ACCEPTED_TITLE);
    const row = screen.getByText(ACCEPTED_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Reopen" }));
    const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
    await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
    await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps a reopen's failure when a refetch withdraws the reopen", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await failAReopen(user);

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === ACCEPTED
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.reopen": unauthorized() } }
          : task,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${ACCEPTED_TITLE}`);
  });

  /**
   * The reopen's own **close**, pressed rather than reasoned about.
   *
   * The matrix called this cell shared with the Accept above it — both clear one
   * selection and neither touches its write, so the expression under test is the
   * same one. That is true of the code as it stands, and a cell nobody drives is
   * a cell that can stop being true quietly, which is the whole reason this file
   * exists. So it is a press now, like the Accept's.
   */
  it("keeps a reopen's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    const dialog = await failAReopen(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${ACCEPTED_TITLE}`);
  });

  it("keeps a create's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    await user.type(within(dialog).getByLabelText("Title"), "Chase column");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await within(dialog).findByText(UNCONFIRMED);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  /**
   * The create's withdrawal, through the trigger it actually has.
   *
   * `task.create` is read off the **project** record rather than off the board's
   * task list, so the refetch that withdraws it is the project's own. The first
   * sweep reached this cell through the compact breakpoint instead — the same
   * `open` expression, a different cause — and a breakpoint is not a permission:
   * what is under test here is the permission.
   */
  it("keeps a create's failure when a refetch withdraws task.create", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    await user.type(within(dialog).getByLabelText("Title"), "Chase column");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await within(dialog).findByText(UNCONFIRMED);

    projectRecords[PROJECT] = projectDetail({
      id: PROJECT,
      name: PROJECT_NAME,
      allowed_actions: projectActions({ "task.create": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // The control went with the permission — the other half of a withdrawal.
    expect(screen.queryByRole("button", { name: "Add a task" })).toBeNull();

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  it("keeps a status move's failure when the refetch withdraws task.update", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(TASK_TITLE);

    const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: /^Move to/ }));
    await screen.findByText(UNCONFIRMED);

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === TASK
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.update": unauthorized() } }
          : task,
      ),
    });
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByText(TASK_TITLE).closest("li") as HTMLElement).queryByRole("button", { name: /^Move to/ }),
      ).toBeNull(),
    );

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${TASK_TITLE}`);
  });

  it("keeps a submit's failure when the refetch withdraws task.submit", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(TASK_TITLE);

    const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Submit for review" }));
    await screen.findByText(UNCONFIRMED);

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === TASK
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.submit": unauthorized() } }
          : task,
      ),
    });
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByText(TASK_TITLE).closest("li") as HTMLElement).queryByRole("button", {
          name: "Submit for review",
        }),
      ).toBeNull(),
    );

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${TASK_TITLE}`);
  });

  /* ------------------------------------------------------------------------ */
  /* The two removals that take the host away, once per **write**               */
  /* ------------------------------------------------------------------------ */

  /**
   * Five writes, each its own `useDeliveryWrite` with its own held subject and
   * its own resolved name — so each owes its own route and unmount case.
   *
   * The matrix had one route cell for the whole component (`—³` on the other
   * four) and no unmount cell at all (`—¹`: "a dialog this screen keeps mounted,
   * and leaving the route is the route column"). Both readings were about the
   * *mechanism* rather than the cell: a walk to a sibling project is a prop
   * change this component survives, and leaving the Work tab is not — the hooks
   * go with it, which is the one removal a generation cannot see.
   */
  const presses: { what: string; label: () => string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "decision",
      label: () => CARD_LABEL,
      press: async (user) => {
        await screen.findByText(CARD_TITLE);
        const row = screen.getByText(CARD_TITLE).closest("li") as HTMLElement;
        await user.click(within(row).getByRole("button", { name: "Accept" }));
        const dialog = await screen.findByRole("dialog", { name: /Accept/ });
        await user.click(within(dialog).getByRole("button", { name: "Accept" }));
      },
    },
    {
      what: "reopen",
      label: () => `${PROJECT_NAME} — ${ACCEPTED_TITLE}`,
      press: async (user) => {
        await screen.findByText(ACCEPTED_TITLE);
        const row = screen.getByText(ACCEPTED_TITLE).closest("li") as HTMLElement;
        await user.click(within(row).getByRole("button", { name: "Reopen" }));
        const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
        await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
        await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
      },
    },
    {
      what: "create",
      label: () => PROJECT_NAME,
      press: async (user) => {
        await screen.findByText(CARD_TITLE);
        await user.click(screen.getByRole("button", { name: "Add a task" }));
        const dialog = await screen.findByRole("dialog", { name: "New task" });
        await user.type(within(dialog).getByLabelText("Title"), "Chase column");
        await user.click(within(dialog).getByRole("button", { name: "Create task" }));
      },
    },
    {
      what: "status move",
      label: () => `${PROJECT_NAME} — ${TASK_TITLE}`,
      press: async (user) => {
        await screen.findByText(TASK_TITLE);
        const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
        await user.click(within(row).getByRole("button", { name: /^Move to/ }));
      },
    },
    {
      what: "submit",
      label: () => `${PROJECT_NAME} — ${TASK_TITLE}`,
      press: async (user) => {
        await screen.findByText(TASK_TITLE);
        const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
        await user.click(within(row).getByRole("button", { name: "Submit for review" }));
      },
    },
  ];

  for (const { what, label, press } of presses) {
    it(`reports a ${what} to the shell when the board walks to another project`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        (projectId: number) => <WorkBoard projectId={projectId} />,
        `/projects/${PROJECT}/work`,
        PROJECT,
        SIBLING,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, label());
    });

    it(`reports a ${what} to the shell when the person leaves the board`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        gone(() => <WorkBoard projectId={PROJECT} />),
        `/projects/${PROJECT}/work`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, label());
    });
  }
});

/* ========================================================================== */
/* 3 — The task record: a decision, an unmounted editor, a walk                */
/* ========================================================================== */

describe("The task record — a failure outlives the dialog and the record", () => {
  it("keeps a decision's failure when a refetch withdraws it", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <TaskRecord projectId={PROJECT} taskId={TASK} />,
      `/projects/${PROJECT}/work/${TASK}`,
    );
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    taskRecords[TASK] = taskDetail({
      id: TASK,
      title: TASK_TITLE,
      allowed_actions: taskActions({ "task.accept": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, TASK_TITLE);
  });

  /**
   * The editor here is the area's one dialog that is really **unmounted** by a
   * withdrawal rather than closed: `editing && !readOnly && live.update ? … :
   * null`. Its notice is the screen's, not the dialog's, which is what makes the
   * unmount survivable — and the region it stays in is the task.
   */
  it("keeps an update's failure when the editor is unmounted by a withdrawal", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <TaskRecord projectId={PROJECT} taskId={TASK} />,
      `/projects/${PROJECT}/work/${TASK}`,
    );
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Edit task" }));
    const editor = await screen.findByRole("dialog", { name: "Edit task" });
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    taskRecords[TASK] = taskDetail({
      id: TASK,
      title: TASK_TITLE,
      allowed_actions: taskActions({ "task.update": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInRegion("article", "Task record", UNCONFIRMED, TASK_TITLE);
  });

  it("keeps a decision's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<TaskRecord projectId={PROJECT} taskId={TASK} />, `/projects/${PROJECT}/work/${TASK}`);
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, TASK_TITLE);
  });

  /** Open the record's Reopen confirmation and fail the decision in it. */
  async function failAReopen(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
    await user.click(screen.getByRole("button", { name: "Reopen" }));
    const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
    await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
    await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps a reopen's failure when a refetch withdraws it", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <TaskRecord projectId={PROJECT} taskId={TASK} />,
      `/projects/${PROJECT}/work/${TASK}`,
    );
    await failAReopen(user);

    taskRecords[TASK] = taskDetail({
      id: TASK,
      title: TASK_TITLE,
      allowed_actions: taskActions({ "task.reopen": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, TASK_TITLE);
  });

  /** The reopen's own close, pressed rather than read off the Accept's. */
  it("keeps a reopen's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<TaskRecord projectId={PROJECT} taskId={TASK} />, `/projects/${PROJECT}/work/${TASK}`);
    const dialog = await failAReopen(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, TASK_TITLE);
  });

  /**
   * The record's **Submit for review** — a sixth write on this screen, pressed
   * straight from the action row with no dialog of its own, and absent from the
   * first matrix altogether: `task.submit` appeared there only as the *board
   * card's* press, which is a different surface with a different notice host.
   *
   * Here the host is the record's in-place `WriteNotice`, so the claim is
   * `namedInRegion`'s weaker one — the region is the record, and it names it.
   */
  it("keeps a submit's failure when a refetch withdraws task.submit", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <TaskRecord projectId={PROJECT} taskId={TASK} />,
      `/projects/${PROJECT}/work/${TASK}`,
    );
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    await screen.findByText(UNCONFIRMED);

    taskRecords[TASK] = taskDetail({
      id: TASK,
      title: TASK_TITLE,
      allowed_actions: taskActions({ "task.submit": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Submit for review" })).toBeNull());

    namedInRegion("article", "Task record", UNCONFIRMED, TASK_TITLE);
  });

  /**
   * The editor again, closed by the person this time rather than unmounted by a
   * withdrawal — the same `WriteNotice`, drawn in place on the record's own
   * region, so the claim is `namedInRegion`'s weaker one. See the header.
   */
  it("keeps an update's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<TaskRecord projectId={PROJECT} taskId={TASK} />, `/projects/${PROJECT}/work/${TASK}`);
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Edit task" }));
    const editor = await screen.findByRole("dialog", { name: "Edit task" });
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await within(editor).findByText(UNCONFIRMED);

    await user.click(within(editor).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInRegion("article", "Task record", UNCONFIRMED, TASK_TITLE);
  });

  /** Open the scope dialog and fail the change in it. */
  async function failAScopeChange(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
    /* The fixture's record is committed, so the offered change is the uncommit. */
    await user.click(screen.getByRole("button", { name: "Take out of scope" }));
    const dialog = await screen.findByRole("dialog", { name: "Take out of scope" });
    await user.type(within(dialog).getByLabelText("Reason"), "Moved to the next phase.");
    await user.click(within(dialog).getByRole("button", { name: "Take out of scope" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps a scope change's failure when a refetch withdraws task.uncommit", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <TaskRecord projectId={PROJECT} taskId={TASK} />,
      `/projects/${PROJECT}/work/${TASK}`,
    );
    await failAScopeChange(user);

    taskRecords[TASK] = taskDetail({
      id: TASK,
      title: TASK_TITLE,
      allowed_actions: taskActions({ "task.uncommit": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInRegion("article", "Task record", UNCONFIRMED, TASK_TITLE);
  });

  /**
   * And the scope dialog's own close. Its selection (`scoping`) is cleared by
   * the same handler shape the decisions use, but it is a *third* flag on this
   * screen and its notice is the in-place one rather than the decisions' list —
   * two reasons the cell is driven rather than read off a sibling's.
   */
  /**
   * The **other direction** of the same hook, and so the other branch of its
   * `authority`: an uncommitted task offers *Commit to scope*, authorized by
   * `task.commit`, which the matrix did not have a row for at all — it listed
   * only `task.uncommit`, which is what this screen's fixture happens to offer.
   *
   * One hook means one removal cell for the pair (the identity, the label and
   * the notice host are the same object); it does not mean one *withdrawal*
   * cell, because the action the request is gated on is picked by the intent.
   */
  it("keeps a commit's failure when a refetch withdraws task.commit", async () => {
    const user = userEvent.setup();
    const uncommitted = (over = {}) =>
      taskDetail({ id: TASK, title: TASK_TITLE, committed: false, allowed_actions: taskActions(over) });
    taskRecords[TASK] = uncommitted();
    const { client: queryClient } = mount(
      <TaskRecord projectId={PROJECT} taskId={TASK} />,
      `/projects/${PROJECT}/work/${TASK}`,
    );
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog", { name: "Commit to scope" });
    await user.type(within(dialog).getByLabelText("Reason"), "Agreed at the December scope review.");
    await user.click(within(dialog).getByRole("button", { name: "Commit to scope" }));
    await within(dialog).findByText(UNCONFIRMED);

    taskRecords[TASK] = uncommitted({ "task.commit": unauthorized() });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInRegion("article", "Task record", UNCONFIRMED, TASK_TITLE);
  });

  it("keeps a scope change's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<TaskRecord projectId={PROJECT} taskId={TASK} />, `/projects/${PROJECT}/work/${TASK}`);
    const dialog = await failAScopeChange(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInRegion("article", "Task record", UNCONFIRMED, TASK_TITLE);
  });

  /* ------------------------------------------------------------------------ */
  /* The two removals that take the host away, once per **write**               */
  /* ------------------------------------------------------------------------ */

  /**
   * This screen owns five writes through `useTaskWrites`, each its own hook —
   * and the matrix had one route cell for the lot (`—³`) and no unmount cell at
   * all. Walking to a sibling task is a prop change (`:taskId` is a prop on one
   * mounted component), which the identity sees; leaving the record for the
   * board, the queue or another tab is the unmount, which only `mountedRef`
   * sees. Both are driven here for every one of the five.
   */
  const presses: { what: string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "decision",
      press: async (user) => {
        await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
        await user.click(screen.getByRole("button", { name: "Accept" }));
        const dialog = await screen.findByRole("dialog", { name: /Accept/ });
        await user.click(within(dialog).getByRole("button", { name: "Accept" }));
      },
    },
    {
      what: "reopen",
      press: async (user) => {
        await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
        await user.click(screen.getByRole("button", { name: "Reopen" }));
        const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
        await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
        await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
      },
    },
    {
      what: "submit",
      press: async (user) => {
        await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
        await user.click(screen.getByRole("button", { name: "Submit for review" }));
      },
    },
    {
      what: "save",
      press: async (user) => {
        await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
        await user.click(screen.getByRole("button", { name: "Edit task" }));
        const editor = await screen.findByRole("dialog", { name: "Edit task" });
        await user.click(within(editor).getByRole("button", { name: "Save changes" }));
      },
    },
    {
      what: "scope change",
      press: async (user) => {
        await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });
        await user.click(screen.getByRole("button", { name: "Take out of scope" }));
        const dialog = await screen.findByRole("dialog", { name: "Take out of scope" });
        await user.type(within(dialog).getByLabelText("Reason"), "Moved to the next phase.");
        await user.click(within(dialog).getByRole("button", { name: "Take out of scope" }));
      },
    },
  ];

  for (const { what, press } of presses) {
    it(`reports a ${what} to the shell when the route walks to another task`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        (taskId: number) => <TaskRecord projectId={PROJECT} taskId={taskId} />,
        `/projects/${PROJECT}/work/${TASK}`,
        TASK,
        302,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, TASK_TITLE);
    });

    it(`reports a ${what} to the shell when the person leaves the record`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        gone(() => <TaskRecord projectId={PROJECT} taskId={TASK} />),
        `/projects/${PROJECT}/work/${TASK}`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, TASK_TITLE);
    });
  }
});

/* ========================================================================== */
/* 4 — The reviews queue                                                       */
/* ========================================================================== */

describe("The reviews queue — a decision's failure outlives the row", () => {
  /**
   * The queue is the one screen in the area with no record in its route: it is
   * cross-project, so there is no *sibling* to walk to. Leaving it is still a
   * removal route, and it is the one below — the hooks unmount, which a
   * generation cannot see, so the answer goes to the shell's outlived notice.
   * Its other closure is the refetch: every write re-reads the queue, and the
   * decided, refused or handed-over row is exactly the row that leaves it.
   */
  function installQueueFetch(seed: () => unknown) {
    const state = { queue: seed() };
    const queueFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), "http://localhost").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      calls.push({ path, method });
      if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
      if (method !== "GET") return answerWrite();
      if (path.endsWith("/reviews")) return json(200, envelope(state.queue));
      if (path.endsWith("/projects")) return json(200, envelope(projects));
      return notFound();
    });
    vi.stubGlobal("fetch", queueFetch);
    return state;
  }

  async function queueScreen(seed: () => unknown) {
    const { ReviewsQueue } = await import("../components/delivery/reviews");
    const state = installQueueFetch(seed);
    return { state, ...mount(<ReviewsQueue />, "/reviews") };
  }

  it("keeps it when the refetch takes the row's decision away", async () => {
    const { reviewList } = await import("./deliveryFixtures");
    const { state, client: queryClient } = await queueScreen(() => reviewList());

    const user = userEvent.setup();
    await screen.findByRole("button", { name: /^Accept$/ });

    await user.click(screen.getByRole("button", { name: /^Accept$/ }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    state.queue = reviewList({
      items: reviewList().items.map((item, index) =>
        index === 0
          ? { ...item, task: { ...item.task, allowed_actions: { ...item.task.allowed_actions, "task.accept": unauthorized() } } }
          : item,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, CARD_TITLE);
  });

  it("keeps it when the person presses Cancel", async () => {
    const { reviewList } = await import("./deliveryFixtures");
    await queueScreen(() => reviewList());

    const user = userEvent.setup();
    await screen.findByRole("button", { name: /^Accept$/ });

    await user.click(screen.getByRole("button", { name: /^Accept$/ }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, CARD_TITLE);
  });

  it("keeps a reopen's failure when the refetch withdraws the reopen", async () => {
    const { reviewList, taskActions: actions, taskRefs } = await import("./deliveryFixtures");
    /* A queue of one, whose only offered decision is the reopen. */
    const row = (reopen: ReturnType<typeof allowed>) => ({
      project: { id: PROJECT, slug: "academy-platform", name: PROJECT_NAME },
      task: taskRefs({
        id: CARD,
        title: CARD_TITLE,
        allowed_actions: actions({ "task.accept": unauthorized(), "task.reopen": reopen }),
      }),
      waiting_since: "2026-12-22T09:30:00Z",
    });
    const { state, client: queryClient } = await queueScreen(() => reviewList({ items: [row(allowed())] }));

    const user = userEvent.setup();
    await screen.findByRole("button", { name: /^Reopen$/ });

    await user.click(screen.getByRole("button", { name: /^Reopen$/ }));
    const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
    await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
    await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
    await within(dialog).findByText(UNCONFIRMED);

    state.queue = reviewList({ items: [row(unauthorized())] });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, CARD_TITLE);
  });

  /** The reopen's own close, pressed rather than read off the Accept's. */
  it("keeps a reopen's failure when the person presses Cancel", async () => {
    const { reviewList, taskActions: actions, taskRefs } = await import("./deliveryFixtures");
    await queueScreen(() =>
      reviewList({
        items: [
          {
            project: { id: PROJECT, slug: "academy-platform", name: PROJECT_NAME },
            task: taskRefs({
              id: CARD,
              title: CARD_TITLE,
              allowed_actions: actions({ "task.accept": unauthorized(), "task.reopen": allowed() }),
            }),
            waiting_since: "2026-12-22T09:30:00Z",
          },
        ],
      }),
    );

    const user = userEvent.setup();
    await screen.findByRole("button", { name: /^Reopen$/ });

    await user.click(screen.getByRole("button", { name: /^Reopen$/ }));
    const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
    await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
    await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
    await within(dialog).findByText(UNCONFIRMED);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, CARD_TITLE);
  });

  /**
   * Leaving the queue — the removal route the matrix had as `—`.
   *
   * "No sibling record to walk to" answers the *prop-change* question and not
   * this one: a person who presses Accept and then goes to a project takes the
   * whole screen off the tree, and an unmount is the one removal a generation
   * cannot see (`superseded()` folds in a `mountedRef` for exactly this). What
   * the decision's answer has to reach from there is the shell's own notice,
   * which outlives every route.
   */
  it("reports a decision to the shell when the person leaves the queue", async () => {
    const { reviewList } = await import("./deliveryFixtures");
    const { ReviewsQueue } = await import("../components/delivery/reviews");
    installQueueFetch(() => reviewList());
    const queryClient = client();
    const wrap = (mounted: boolean) => (
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/reviews"]}>
            <OutlivedWriteNotices />
            {mounted ? <ReviewsQueue /> : null}
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(true));

    const user = userEvent.setup();
    await screen.findByRole("button", { name: /^Accept$/ });

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(screen.getByRole("button", { name: /^Accept$/ }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(false));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    outlivedInShell(UNCONFIRMED, CARD_TITLE);
  });

  /**
   * The **reopen's** own unmount, pressed rather than read off the Accept's.
   *
   * The matrix had this cell as `—⁷` ("shared with the Accept beside it"), which
   * is true of the two `setXingTaskId(null)` handlers and not of the hooks: they
   * are two `useDeliveryWrite`s with two identities and two resolved names, and
   * a cell nobody presses is one that can stop being true quietly.
   */
  it("reports a reopen to the shell when the person leaves the queue", async () => {
    const { reviewList, taskActions: actions, taskRefs } = await import("./deliveryFixtures");
    const { ReviewsQueue } = await import("../components/delivery/reviews");
    installQueueFetch(() =>
      reviewList({
        items: [
          {
            project: { id: PROJECT, slug: "academy-platform", name: PROJECT_NAME },
            task: taskRefs({
              id: CARD,
              title: CARD_TITLE,
              allowed_actions: actions({ "task.accept": unauthorized(), "task.reopen": allowed() }),
            }),
            waiting_since: "2026-12-22T09:30:00Z",
          },
        ],
      }),
    );
    const user = userEvent.setup();

    await afterRemoval(
      gone(() => <ReviewsQueue />),
      "/reviews",
      true,
      false,
      async () => {
        await screen.findByRole("button", { name: /^Reopen$/ });
        await user.click(screen.getByRole("button", { name: /^Reopen$/ }));
        const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
        await user.type(within(dialog).getByLabelText(/reason/i), "Chase column is missing.");
        await user.click(within(dialog).getByRole("button", { name: "Reopen" }));
      },
    );

    outlivedInShell(UNCONFIRMED, CARD_TITLE);
  });
});

/* ========================================================================== */
/* 5 — The scope editor                                                       */
/* ========================================================================== */

describe("The scope editor — a scope change's failure outlives its reason dialog", () => {
  /** Open 301's reason dialog and fail the commit in it. */
  async function failACommit(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(TASK_TITLE);
    const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Save change" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  /**
   * Cancel, which is the handler the first sweep never reached: it does not
   * merely close the dialog, it is the one closure the screen writes by hand.
   */
  it("keeps it when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />);
    const dialog = await failACommit(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${TASK_TITLE}`);
  });

  it("keeps the second failure when a retry fails and Escape closes the dialog", async () => {
    const user = userEvent.setup();
    mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />);
    const dialog = await failACommit(user);

    await failARetry(user, dialog, timedOut, TIMED_OUT);

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(TIMED_OUT, `${PROJECT_NAME} — ${TASK_TITLE}`);
  });

  it("keeps it when a refetch withdraws the change", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />);
    await screen.findByText(TASK_TITLE);

    const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Save change" }));
    await within(dialog).findByText(UNCONFIRMED);

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === TASK
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.commit": unauthorized() } }
          : task,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${TASK_TITLE}`);
  });

  /**
   * The **other direction** of the same hook: a committed row offers *Take out
   * of scope*, gated on `task.uncommit`. The matrix listed only
   * `task.commit, scope editor`, which is the direction row 301 happens to be
   * in. One hook, one removal cell; two actions, two withdrawal cells.
   */
  it("keeps an uncommit's failure when a refetch withdraws task.uncommit", async () => {
    const user = userEvent.setup();
    /* 302 is a committed row in the fixture, so the uncommit is what it offers. */
    const COMMITTED = 302;
    const COMMITTED_TITLE = "Chase state transitions";
    const { client: queryClient } = mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />);
    await screen.findByText(COMMITTED_TITLE);

    const row = screen.getByText(COMMITTED_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Take out of scope" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Save change" }));
    await within(dialog).findByText(UNCONFIRMED);

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === COMMITTED
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.uncommit": unauthorized() } }
          : task,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — ${COMMITTED_TITLE}`);
  });

  /* The baseline is the second write behind the same reason dialog, and a
     selection of its own rather than the absence of a task's — so it has its own
     two cells. The record it names is the project: a baseline has no row. */
  async function failABaseline(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(TASK_TITLE);
    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    const dialog = await screen.findByRole("dialog", { name: "Set the scope baseline" });
    await user.click(within(dialog).getByRole("button", { name: "Save baseline" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps a baseline's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />);
    const dialog = await failABaseline(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  it("keeps a baseline's failure when a refetch withdraws scope.baseline_set", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />);
    await failABaseline(user);

    projectRecords[PROJECT] = projectDetail({
      id: PROJECT,
      name: PROJECT_NAME,
      allowed_actions: projectActions({ "scope.baseline_set": unauthorized() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  /* ------------------------------------------------------------------------ */
  /* The two removals that take the host away, once per **write**               */
  /* ------------------------------------------------------------------------ */

  /**
   * The baseline and a task's scope change are two hooks behind one reason
   * dialog, with two identities (the project, and the project plus the task the
   * `intent` names) and two resolved labels — so the route cell the matrix gave
   * the commit alone is owed by the baseline too. And leaving the overview is
   * the unmount neither of them had.
   */
  const presses: { what: string; label: () => string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "scope change",
      label: () => `${PROJECT_NAME} — ${TASK_TITLE}`,
      press: async (user) => {
        await screen.findByText(TASK_TITLE);
        const row = screen.getByText(TASK_TITLE).closest("li") as HTMLElement;
        await user.click(within(row).getByRole("button", { name: "Commit to scope" }));
        await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save change" }));
      },
    },
    {
      what: "baseline",
      label: () => PROJECT_NAME,
      press: async (user) => {
        await screen.findByText(TASK_TITLE);
        await user.click(screen.getByRole("button", { name: "Set baseline" }));
        const dialog = await screen.findByRole("dialog", { name: "Set the scope baseline" });
        await user.click(within(dialog).getByRole("button", { name: "Save baseline" }));
      },
    },
  ];

  for (const { what, label, press } of presses) {
    it(`reports a ${what} to the shell when the editor walks to another project`, async () => {
      const user = userEvent.setup();
      const progress = progressOut();
      await afterRemoval(
        (projectId: number) => <ScopeEditor projectId={projectId} progress={progress} />,
        `/projects/${PROJECT}`,
        PROJECT,
        SIBLING,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, label());
    });

    it(`reports a ${what} to the shell when the person leaves the overview`, async () => {
      const user = userEvent.setup();
      const progress = progressOut();
      await afterRemoval(
        gone(() => <ScopeEditor projectId={PROJECT} progress={progress} />),
        `/projects/${PROJECT}`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, label());
    });
  }
});

/* ========================================================================== */
/* 6 — The members panel, and the add-member form (G4)                         */
/* ========================================================================== */

describe("The members panel — a row's failure outlives the row's control", () => {
  /**
   * No dialog here: a role change is pressed straight from its row. What goes is
   * the **control**, when the refetch withdraws `member.update` — and the panel
   * notice is a sibling of the table, so it stays.
   */
  it("keeps a role change's failure when the refetch withdraws the control", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <MembersPanel projectId={PROJECT} projectName={PROJECT_NAME} addAction={allowed()} />,
    );
    const row = await screen.findByRole("row", { name: /Anna Karimova/ });
    const name = within(row).getByRole("button", { name: /Make (member|manager)/ }).textContent ?? "";
    await user.click(within(row).getByRole("button", { name: new RegExp(name) }));
    await screen.findByText(UNCONFIRMED);

    members = memberList({
      items: livingMembers().items.map((member) =>
        member.display_name === "Anna Karimova"
          ? { ...member, allowed_actions: { ...member.allowed_actions, "member.update": unauthorized() } }
          : member,
      ),
    }) as MemberList;
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByRole("row", { name: /Anna Karimova/ })).queryByRole("button", { name: /Make (member|manager)/ }),
      ).toBeNull(),
    );

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — Anna Karimova`);
  });

  it("keeps a removal's failure when the refetch withdraws member.delete", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <MembersPanel projectId={PROJECT} projectName={PROJECT_NAME} addAction={allowed()} />,
    );
    const row = await screen.findByRole("row", { name: /Anna Karimova/ });
    await user.click(within(row).getByRole("button", { name: /Remove/ }));
    await screen.findByText(UNCONFIRMED);

    members = memberList({
      items: livingMembers().items.map((member) =>
        member.display_name === "Anna Karimova"
          ? { ...member, allowed_actions: { ...member.allowed_actions, "member.delete": unauthorized() } }
          : member,
      ),
    }) as MemberList;
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByRole("row", { name: /Anna Karimova/ })).queryByRole("button", { name: /Remove/ }),
      ).toBeNull(),
    );

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — Anna Karimova`);
  });

  /**
   * The route change, on the component that holds both of these writes.
   *
   * The overview renders this panel inside its own read, one mounted component
   * per `:projectId`, so walking to a sibling is a prop change: the hook's
   * identity moves and the answer to the request still out belongs to the
   * project it named, not to the one now on screen. Exercised once for the
   * component, as every other route cell is.
   */
  const MEMBER_LABEL = `${PROJECT_NAME} — Anna Karimova`;

  /**
   * The role change and the removal are two hooks, each naming the row as its
   * request goes out — so the route cell the matrix gave the role change alone
   * is owed by the removal too, and both owe the unmount cell the overview's
   * panels never had.
   */
  const presses: { what: string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "role change",
      press: async (user) => {
        const row = await screen.findByRole("row", { name: /Anna Karimova/ });
        await user.click(within(row).getByRole("button", { name: /Make (member|manager)/ }));
      },
    },
    {
      what: "removal",
      press: async (user) => {
        const row = await screen.findByRole("row", { name: /Anna Karimova/ });
        await user.click(within(row).getByRole("button", { name: /Remove/ }));
      },
    },
  ];

  for (const { what, press } of presses) {
    it(`reports a ${what} to the shell when the panel walks to another project`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        ({ id, name }: { id: number; name: string }) => (
          <MembersPanel projectId={id} projectName={name} addAction={allowed()} />
        ),
        `/projects/${PROJECT}`,
        { id: PROJECT, name: PROJECT_NAME },
        { id: SIBLING, name: "Parent Portal" },
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, MEMBER_LABEL);
    });

    it(`reports a ${what} to the shell when the person leaves the overview`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        gone(() => <MembersPanel projectId={PROJECT} projectName={PROJECT_NAME} addAction={allowed()} />),
        `/projects/${PROJECT}`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, MEMBER_LABEL);
    });
  }
});

describe("The add-member form — G4, the gap Leo un-waived", () => {
  /**
   * `AddMemberForm` rendered `null` the moment `member.add` was withdrawn, with
   * its `WriteNotice` inside that return — so the refetch most likely to carry a
   * withdrawal was also the one that erased the add it had just refused, and
   * there was nowhere for the sentence to go.
   *
   * The notice is a `WriteNoticeList` outside that branch now: the picker goes
   * with the authority, the entry stays, and `canRetry` — the same authority,
   * per entry — takes the Try again with the control that launched the write.
   * Its siblings are in `w6-g4-add-member-orphan.test.tsx`, which drives the
   * rest of the ruling (the candidate change, the key, the replay).
   */
  it("keeps a failed add when member.add is withdrawn and the picker goes", async () => {
    const user = userEvent.setup();
    const { rerender } = mount(
      <AddMemberForm projectId={PROJECT} action={allowed()} projectName={PROJECT_NAME} />,
    );
    const picker = await screen.findByLabelText("Account");
    await user.selectOptions(picker, "9");
    await user.click(screen.getByRole("button", { name: "Add member" }));
    await screen.findByText(UNCONFIRMED);

    // The withdrawal arrives as the prop the Members panel re-reads every render.
    rerender(
      <QueryClientProvider client={client()}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}`]}>
            <OutlivedWriteNotices />
            <AddMemberForm projectId={PROJECT} action={unauthorized()} projectName={PROJECT_NAME} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );

    // The picker really is gone — this is the early return, not a disabled form.
    await waitFor(() => expect(screen.queryByLabelText("Account")).toBeNull());

    /* `namedInNotice` now, not the weakest form: the list draws the candidate's
       own name, resolved as the request went out. */
    const notice = namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — Nigora Tursunova`);
    // And the re-send goes with the authority it would have gone out on.
    expect(within(notice).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  /**
   * The press, pressed and held, then the picker it belongs to taken away.
   *
   * One helper for both removals this form has, as every other hook in the table
   * uses it: a walk to a sibling project (a prop change — the project is this
   * create's identity now that the candidate is not) and leaving the overview
   * altogether (the removal a generation cannot see). Either way the answer is
   * the shell's to say, naming the candidate the request was sent for.
   */
  const CANDIDATE_LABEL = `${PROJECT_NAME} — Nigora Tursunova`;
  const pressAdd = (user: ReturnType<typeof userEvent.setup>) => async () => {
    await user.selectOptions(await screen.findByLabelText("Account"), "9");
    await user.click(screen.getByRole("button", { name: "Add member" }));
  };

  it("reports an add to the shell when the form walks to another project", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      ({ id, name }: { id: number; name: string }) => (
        <AddMemberForm projectId={id} action={allowed()} projectName={name} />
      ),
      `/projects/${PROJECT}`,
      { id: PROJECT, name: PROJECT_NAME },
      { id: SIBLING, name: "Parent Portal" },
      pressAdd(user),
    );

    outlivedInShell(UNCONFIRMED, CANDIDATE_LABEL);
  });

  it("reports an add to the shell when the person leaves the overview", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      gone(() => <AddMemberForm projectId={PROJECT} action={allowed()} projectName={PROJECT_NAME} />),
      `/projects/${PROJECT}`,
      true,
      false,
      pressAdd(user),
    );

    outlivedInShell(UNCONFIRMED, CANDIDATE_LABEL);
  });
});

/* ========================================================================== */
/* 7 — The icon panel's disclosure                                             */
/* ========================================================================== */

describe("The icon panel — an upload's failure outlives the disclosure", () => {
  it("keeps it when a withdrawal takes both icon actions and the disclosure", async () => {
    const user = userEvent.setup();
    const { rerender } = mount(
      <IconPanel
        projectId={PROJECT}
        projectName={PROJECT_NAME}
        icon={iconDetail()}
        projectVersion={3}
        uploadAction={allowed()}
        readOnly={false}
      />,
    );
    await user.click(await screen.findByRole("button", { name: "Project icon" }));
    await user.click(screen.getByRole("button", { name: "Remove icon" }));
    await screen.findByText(UNCONFIRMED);

    // Both actions gone: the disclosure is offered while *either* is live.
    rerender(
      <QueryClientProvider client={client()}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}`]}>
            <OutlivedWriteNotices />
            <IconPanel
              projectId={PROJECT}
              projectName={PROJECT_NAME}
              icon={iconDetail({ allowed_actions: { "icon.delete": unauthorized() } })}
              projectVersion={3}
              uploadAction={unauthorized()}
              readOnly={false}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.queryByRole("button", { name: "Project icon" })).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — project icon`);
  });

  /**
   * The disclosure's "close" is the person pressing its own trigger again — the
   * nearest thing this surface has to a Cancel, and the one removal route a
   * disclosure has that a dialog does not.
   */
  it("keeps it when the person presses the disclosure shut", async () => {
    const user = userEvent.setup();
    mount(
      <IconPanel
        projectId={PROJECT}
        projectName={PROJECT_NAME}
        icon={iconDetail()}
        projectVersion={3}
        uploadAction={allowed()}
        readOnly={false}
      />,
    );
    const trigger = await screen.findByRole("button", { name: "Project icon" });
    await user.click(trigger);
    await user.click(screen.getByRole("button", { name: "Remove icon" }));
    await screen.findByText(UNCONFIRMED);

    await user.click(trigger);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Remove icon" })).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — project icon`);
  });

  /**
   * The upload is the panel's *other* write — its own hook, merged into the same
   * list — so it has a cell of its own rather than being read off the delete's.
   */
  it("keeps an upload's failure when a withdrawal takes the disclosure", async () => {
    const user = userEvent.setup();
    const { rerender } = mount(
      <IconPanel
        projectId={PROJECT}
        projectName={PROJECT_NAME}
        icon={iconDetail()}
        projectVersion={3}
        uploadAction={allowed()}
        readOnly={false}
      />,
    );
    await user.click(await screen.findByRole("button", { name: "Project icon" }));
    await user.upload(
      screen.getByLabelText("Replace the project icon"),
      new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" }),
    );
    await screen.findByText(UNCONFIRMED);

    rerender(
      <QueryClientProvider client={client()}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}`]}>
            <OutlivedWriteNotices />
            <IconPanel
              projectId={PROJECT}
              projectName={PROJECT_NAME}
              icon={iconDetail({ allowed_actions: { "icon.delete": unauthorized() } })}
              projectVersion={3}
              uploadAction={unauthorized()}
              readOnly={false}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.queryByRole("button", { name: "Project icon" })).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — project icon`);
  });

  /**
   * The upload's own **close**: the disclosure pressed shut over a failed
   * upload, rather than read off the delete's case above.
   *
   * One trigger serves both writes, so the mechanism really is shared — but the
   * two writes are two hooks merged into one list, and a cell nobody presses is
   * a cell that can stop being true quietly.
   */
  it("keeps an upload's failure when the person presses the disclosure shut", async () => {
    const user = userEvent.setup();
    mount(
      <IconPanel
        projectId={PROJECT}
        projectName={PROJECT_NAME}
        icon={iconDetail()}
        projectVersion={3}
        uploadAction={allowed()}
        readOnly={false}
      />,
    );
    const trigger = await screen.findByRole("button", { name: "Project icon" });
    await user.click(trigger);
    await user.upload(
      screen.getByLabelText("Replace the project icon"),
      new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" }),
    );
    await screen.findByText(UNCONFIRMED);

    await user.click(trigger);
    await waitFor(() => expect(screen.queryByLabelText("Replace the project icon")).toBeNull());

    namedInNotice(UNCONFIRMED, `${PROJECT_NAME} — project icon`);
  });

  /**
   * The route change for this panel: the workspace header draws it from the
   * project record it is reading, so a walk to a sibling is a prop change on one
   * mounted component — and the icon that was being replaced belongs to the
   * project the request named.
   */
  const ICON_LABEL = `${PROJECT_NAME} — project icon`;

  /**
   * One disclosure, **two hooks**: the upload and the removal are merged into
   * one notice list but hold their own subjects and open their own generations,
   * so the route cell the matrix gave the removal alone is owed by the upload
   * too — and the panel, which lives inside the workspace header, is unmounted
   * outright when the person leaves the overview.
   */
  const presses: { what: string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "removal",
      press: async (user) => {
        await user.click(await screen.findByRole("button", { name: "Project icon" }));
        await user.click(screen.getByRole("button", { name: "Remove icon" }));
      },
    },
    {
      what: "upload",
      press: async (user) => {
        await user.click(await screen.findByRole("button", { name: "Project icon" }));
        await user.upload(
          screen.getByLabelText("Replace the project icon"),
          new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" }),
        );
      },
    },
  ];

  const panel = (id: number, name: string) => (
    <IconPanel
      projectId={id}
      projectName={name}
      icon={iconDetail()}
      projectVersion={3}
      uploadAction={allowed()}
      readOnly={false}
    />
  );

  for (const { what, press } of presses) {
    it(`reports an icon ${what} to the shell when the panel walks to another project`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        ({ id, name }: { id: number; name: string }) => panel(id, name),
        `/projects/${PROJECT}`,
        { id: PROJECT, name: PROJECT_NAME },
        { id: SIBLING, name: "Parent Portal" },
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, ICON_LABEL);
    });

    it(`reports an icon ${what} to the shell when the person leaves the overview`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        gone(() => panel(PROJECT, PROJECT_NAME)),
        `/projects/${PROJECT}`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(UNCONFIRMED, ICON_LABEL);
    });
  }
});

/* ========================================================================== */
/* 8 — The project editor and the portfolio's create                           */
/* ========================================================================== */

describe("The project editor — a save's failure outlives the dialog", () => {
  const detail = () => projectDetail({ id: PROJECT, name: PROJECT_NAME });
  const SETTLED = { pending: false, failed: false, retry: () => {} };

  /**
   * The workspace's own two lines around this dialog, so a closure here goes
   * through the handlers the app really has.
   *
   * Forcing `open={false}` with a no-op `onClose` — what the first sweep did —
   * takes the dialog off the screen without running `ProjectEditDialog`'s own
   * close handler, which is where this surface erased the outcome. The shell
   * holds `editing`, draws the dialog from `editing && isActionLive(…)`, hands
   * over `onClose={() => setEditing(false)}`, and clears the flag when the
   * action is withdrawn — see `ProjectWorkspace`.
   */
  function EditorHost({ record }: { record: ReturnType<typeof detail> }) {
    const [editing, setEditing] = useState(true);
    const offered = isActionLive(record.allowed_actions?.["project.update"]);
    useClearWhenWithdrawn(!editing || offered, () => setEditing(false));
    return (
      <ProjectEditDialog
        open={editing && offered}
        project={record}
        version={3}
        refresh={SETTLED}
        onClose={() => setEditing(false)}
      />
    );
  }

  /** Fail the save, with the sentence starting inside the dialog. */
  async function failASave(user: ReturnType<typeof userEvent.setup>) {
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps it when the person presses Escape", async () => {
    const user = userEvent.setup();
    mount(<EditorHost record={detail()} />);
    await failASave(user);

    // This dialog's only dismissal: there is no Cancel beside Save changes.
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  it("keeps it when the backdrop is pressed", async () => {
    const user = userEvent.setup();
    mount(<EditorHost record={detail()} />);
    const dialog = await failASave(user);

    const backdrop = dialog.closest(".delivery-dialog__backdrop") as HTMLElement;
    await user.click(backdrop);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  it("keeps it when a refetch withdraws project.update and closes the dialog", async () => {
    const user = userEvent.setup();
    const { rerender } = mount(<EditorHost record={detail()} />);
    await failASave(user);

    // The withdrawal arrives as the record the shell re-reads on every render.
    rerender(
      <QueryClientProvider client={client()}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}`]}>
            <OutlivedWriteNotices />
            <EditorHost
              record={projectDetail({
                id: PROJECT,
                name: PROJECT_NAME,
                allowed_actions: projectActions({ "project.update": unauthorized() }),
              })}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, PROJECT_NAME);
  });

  /**
   * The workspace renders this dialog as `record ? … : null`, so a read that
   * stops producing the record **unmounts** the hook — the one removal a
   * generation cannot see, which is why `superseded()` folds in a `mountedRef`
   * and routes the answer to the shell.
   */
  it("reports it to the shell when the host unmounts with the write still out", async () => {
    const user = userEvent.setup();
    const record = detail();
    const queryClient = client();
    const wrap = (mounted: boolean) => (
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}`]}>
            <OutlivedWriteNotices />
            {mounted ? (
              <ProjectEditDialog open project={record} version={3} refresh={SETTLED} onClose={() => {}} />
            ) : null}
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(true));

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(await screen.findByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(false));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    outlivedInShell(UNCONFIRMED, PROJECT_NAME);
  });

  /**
   * And the route change, which the matrix folded into the unmount above (⁹).
   *
   * They are two different removals: a walk whose read has **not** answered
   * unmounts the dialog (`record ? … : null`), and a walk whose record is
   * already cached hands this same mounted dialog project 42's record — a prop
   * change, which the identity sees and the `mountedRef` does not. Both end in
   * the shell's notice, and only a press proves each one does.
   */
  it("reports it to the shell when the dialog is handed another project", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      (record: ReturnType<typeof detail>) => (
        <ProjectEditDialog open project={record} version={3} refresh={SETTLED} onClose={() => {}} />
      ),
      `/projects/${PROJECT}`,
      detail(),
      projectDetail({ id: SIBLING, name: "Parent Portal" }),
      async () => {
        await user.click(await screen.findByRole("button", { name: "Save changes" }));
      },
    );

    outlivedInShell(UNCONFIRMED, PROJECT_NAME);
  });
});

describe("The portfolio — a create's failure outlives its dialog", () => {
  /**
   * Open New project and fail the create.
   *
   * There is no *sibling* for this write's identity to move to —
   * `CreateProjectDialog` writes into the one collection this app has — but
   * leaving the portfolio is still a removal route, and it has its own case
   * below.
   */
  async function failACreate(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText(PROJECT_NAME);
    await user.click(screen.getByRole("button", { name: "New project" }));
    const dialog = await screen.findByRole("dialog", { name: "New project" });
    await user.type(within(dialog).getByLabelText("Name"), "Exam board");
    await user.type(within(dialog).getByLabelText("Short name"), "exam-board");
    await user.click(within(dialog).getByRole("button", { name: "Create project" }));
    await within(dialog).findByText(UNCONFIRMED);
    return dialog;
  }

  it("keeps it when a refetch withdraws project.create", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(<ProjectPortfolio />, "/projects");
    await failACreate(user);

    projects = projectList({ allowed_actions: { "project.create": unauthorized() } });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // A create into the collection: "New project" is the name it files under.
    namedInNotice(UNCONFIRMED, "New project");
  });

  it("keeps it when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<ProjectPortfolio />, "/projects");
    const dialog = await failACreate(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(UNCONFIRMED, "New project");
  });

  /**
   * And leaving the portfolio with the create still out.
   *
   * The identity cannot move, but the *hook* can go: opening a project while a
   * create is in flight unmounts the screen that owns it, and an unmount is the
   * removal `superseded()`'s `mountedRef` exists for. The create's answer then
   * belongs to the shell's notice, as every outlived write's does.
   */
  it("reports it to the shell when the person leaves the portfolio", async () => {
    const user = userEvent.setup();
    const queryClient = client();
    const wrap = (mounted: boolean) => (
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects"]}>
            <OutlivedWriteNotices />
            {mounted ? <ProjectPortfolio /> : null}
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(true));
    await screen.findByText(PROJECT_NAME);

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(screen.getByRole("button", { name: "New project" }));
    const dialog = await screen.findByRole("dialog", { name: "New project" });
    await user.type(within(dialog).getByLabelText("Name"), "Exam board");
    await user.type(within(dialog).getByLabelText("Short name"), "exam-board");
    await user.click(within(dialog).getByRole("button", { name: "Create project" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(false));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    outlivedInShell(UNCONFIRMED, "New project");
  });
});

/* ========================================================================== */
/* 9 — The documents tab                                                       */
/* ========================================================================== */

describe("The documents tab — a failure outlives its dialog", () => {
  /**
   * The collection this screen writes into, as its own hook names it.
   *
   * Not the project's *name*: this tab reads no project record, and inventing a
   * second read only for a label would hand every documents test another query —
   * see `ProjectDocuments`. `Project 41` is what the notice really says, and it
   * is what attribution means here.
   */
  const COLLECTION = `Project ${PROJECT}`;

  /** Open New document, attach a file and fail the create inside the dialog. */
  async function failACreate(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText("Statement of work");
    await user.click(screen.getByRole("button", { name: "New document" }));
    const dialog = await screen.findByRole("dialog");
    await user.upload(
      within(dialog).getByLabelText(/file/i),
      new File([new Uint8Array([1, 2, 3])], "sow.pdf", { type: "application/pdf" }),
    );
    await user.type(within(dialog).getByLabelText("Title"), "Scope note");
    await user.click(within(dialog).getByRole("button", { name: /Create|Upload/ }));
    await within(dialog).findByText(DOCUMENT_BUSY);
    return dialog;
  }

  it("keeps a create's failure when a refetch withdraws document.create", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <ProjectDocuments projectId={PROJECT} />,
      `/projects/${PROJECT}/documents`,
    );
    await failACreate(user);

    documents = documentList({ allowed_actions: collectionActions({ "document.create": unauthorizedDoc() }) });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    /* The strict form, on the collection the create was for. Asserting the
       sentence against an *existing* row ("Statement of work", which this create
       has nothing to do with) would pass whatever the notice were attributed to
       — which is the whole reason this is the named assertion now. */
    namedInNotice(DOCUMENT_BUSY, COLLECTION);
  });

  it("keeps a create's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);
    const dialog = await failACreate(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_BUSY, COLLECTION);
  });

  it("keeps the second failure when a retry fails and the withdrawal follows", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <ProjectDocuments projectId={PROJECT} />,
      `/projects/${PROJECT}/documents`,
    );
    const dialog = await failACreate(user);

    /* §11 row 10 for the re-send — a create carries the bytes, so "it did not
       finish uploading in time" is this vocabulary's own 408. */
    await failARetry(user, dialog, uploadTimedOut, DOCUMENT_TIMEOUT);

    documents = documentList({ allowed_actions: collectionActions({ "document.create": unauthorizedDoc() }) });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_TIMEOUT, COLLECTION);
  });

  it("keeps an archive's failure when the refetch withdraws document.archive", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <ProjectDocuments projectId={PROJECT} />,
      `/projects/${PROJECT}/documents`,
    );
    await screen.findByText("Statement of work");

    const row = screen.getByRole("row", { name: /Statement of work/ });
    await user.click(within(row).getByRole("button", { name: "Archive" }));
    await screen.findByText(DOCUMENT_BUSY);

    documents = documentList({
      items: [documentRead({ allowed_actions: documentActions({ "document.archive": unauthorizedDoc() }) })],
    });
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByRole("row", { name: /Statement of work/ })).queryByRole("button", { name: "Archive" }),
      ).toBeNull(),
    );

    namedInNotice(DOCUMENT_BUSY, `${COLLECTION} — Statement of work`);
  });

  /**
   * The row's **other direction**, and so the other branch of the same hook's
   * `authority`: an archived row offers Unarchive, gated on
   * `document.unarchive`. One hook means one removal cell for the pair, since
   * the identity, the resolved label and the notice host are the same object; it
   * does not mean one *withdrawal* cell, because the intent picks the action.
   */
  it("keeps an unarchive's failure when the refetch withdraws document.unarchive", async () => {
    const user = userEvent.setup();
    const archived = (over = {}) => [
      documentRead({
        archived_at: "2026-12-22T10:00:00+00:00",
        allowed_actions: documentActions({
          "document.archive": ineligibleDoc("DOCUMENT_ARCHIVED"),
          "document.unarchive": allowedDoc(),
          ...over,
        }),
      }),
    ];
    documents = documentList({ items: archived() });
    const { client: queryClient } = mount(
      <ProjectDocuments projectId={PROJECT} />,
      `/projects/${PROJECT}/documents`,
    );
    await screen.findByText("Statement of work");

    const row = screen.getByRole("row", { name: /Statement of work/ });
    await user.click(within(row).getByRole("button", { name: "Unarchive" }));
    await screen.findByText(DOCUMENT_BUSY);

    documents = documentList({ items: archived({ "document.unarchive": unauthorizedDoc() }) });
    await refetch(queryClient);
    await waitFor(() =>
      expect(
        within(screen.getByRole("row", { name: /Statement of work/ })).queryByRole("button", { name: "Unarchive" }),
      ).toBeNull(),
    );

    namedInNotice(DOCUMENT_BUSY, `${COLLECTION} — Statement of work`);
  });

  /* ------------------------------------------------------------------------ */
  /* The two removals that take the host away, once per **write**               */
  /* ------------------------------------------------------------------------ */

  /**
   * The create and a row's archive are two hooks — the create named by the
   * collection, the archive by the row it resolves as the request goes out — so
   * the route cell the matrix gave the create alone is owed by the archive too,
   * and leaving the Documents tab is the unmount neither of them had.
   */
  const presses: { what: string; label: () => string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "create",
      label: () => COLLECTION,
      press: async (user) => {
        await screen.findByText("Statement of work");
        await user.click(screen.getByRole("button", { name: "New document" }));
        const dialog = await screen.findByRole("dialog");
        await user.upload(
          within(dialog).getByLabelText(/file/i),
          new File([new Uint8Array([1, 2, 3])], "sow.pdf", { type: "application/pdf" }),
        );
        await user.type(within(dialog).getByLabelText("Title"), "Scope note");
        await user.click(within(dialog).getByRole("button", { name: /Create|Upload/ }));
      },
    },
    {
      what: "row archive",
      label: () => `${COLLECTION} — Statement of work`,
      press: async (user) => {
        await screen.findByText("Statement of work");
        const row = screen.getByRole("row", { name: /Statement of work/ });
        await user.click(within(row).getByRole("button", { name: "Archive" }));
      },
    },
  ];

  for (const { what, label, press } of presses) {
    it(`reports a ${what} to the shell when the tab walks to another project`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        (projectId: number) => <ProjectDocuments projectId={projectId} />,
        `/projects/${PROJECT}/documents`,
        PROJECT,
        SIBLING,
        () => press(user),
      );

      outlivedInShell(DOCUMENT_BUSY, label());
    });

    it(`reports a ${what} to the shell when the person leaves the documents tab`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        gone(() => <ProjectDocuments projectId={PROJECT} />),
        `/projects/${PROJECT}/documents`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(DOCUMENT_BUSY, label());
    });
  }
});

describe("The document record — a failure outlives its dialog", () => {
  /** The revision the fixture's decision is pressed on: r3, the latest. */
  const REVISION = "Statement of work revision 3";

  /** Approve r3 and fail the decision inside its dialog. */
  async function failAnApproval(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByRole("button", { name: "Approve" });
    await user.click(screen.getByRole("button", { name: "Approve" }));
    const dialog = await screen.findByRole("dialog", { name: /Approve r3/ });
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));
    await within(dialog).findByText(DOCUMENT_BUSY);
    return dialog;
  }

  it("keeps a decision's failure when a refetch withdraws revision.approve", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await failAnApproval(user);

    revisions = revisionList({
      items: revisionList().items.map((item, index) =>
        index === 0
          ? { ...item, allowed_actions: { ...item.allowed_actions, "revision.approve": unauthorizedDoc() } }
          : item,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Record approval" })).toBeNull());

    /* The document **and the revision**: approving r3 and approving r1 are two
       different presses, so a sentence that named only the document — or named
       nothing at all, which is what the first sweep asserted — does not say
       which decision did not land. */
    namedInNotice(DOCUMENT_BUSY, REVISION);
  });

  it("keeps a decision's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await failAnApproval(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_BUSY, REVISION);
  });

  /**
   * Reject r3 and fail *that* decision inside its dialog.
   *
   * `revision.reject` was absent from the matrix altogether, read as a detail of
   * the approval beside it. It is the same hook, and that is exactly the reason
   * it needs its own cases: approve and reject are two opposite requests through
   * one `decide`, told apart only by the `decision` member of its identity key
   * and by which action its `authority` resolves — so "the approval's cases
   * cover it" is a claim about one branch of a conditional, tested on the other
   * branch. A rejection also has to carry a note, which the approval does not.
   */
  async function failARejection(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByRole("button", { name: "Reject" });
    await user.click(screen.getByRole("button", { name: "Reject" }));
    const dialog = await screen.findByRole("dialog", { name: /Reject r3/ });
    await user.type(within(dialog).getByLabelText(/note/i), "Payment terms are still wrong.");
    await user.click(within(dialog).getByRole("button", { name: "Record rejection" }));
    await within(dialog).findByText(DOCUMENT_BUSY);
    return dialog;
  }

  it("keeps a rejection's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await failARejection(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_BUSY, REVISION);
  });

  it("keeps a rejection's failure when a refetch withdraws revision.reject", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await failARejection(user);

    /* Only the reject: the approve beside it stays live, which is what makes
       this the *other* branch of `authority` rather than the approval's case
       again. */
    revisions = revisionList({
      items: revisionList().items.map((item, index) =>
        index === 0
          ? { ...item, allowed_actions: { ...item.allowed_actions, "revision.reject": unauthorizedDoc() } }
          : item,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Record rejection" })).toBeNull());

    namedInNotice(DOCUMENT_BUSY, REVISION);
  });

  /** Open "Upload new revision", attach a file and fail the upload. */
  async function failARevisionUpload(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "Upload new revision" }));
    const dialog = await screen.findByRole("dialog", { name: "Upload new revision" });
    await user.upload(
      within(dialog).getByLabelText(/file/i),
      new File([new Uint8Array([1, 2, 3])], "sow-v4.pdf", { type: "application/pdf" }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Upload revision" }));
    await within(dialog).findByText(DOCUMENT_BUSY);
    return dialog;
  }

  it("keeps a revision upload's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await failARevisionUpload(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // An upload is about the document, not about a revision that does not exist
    // yet: the record's own title is the whole name.
    namedInNotice(DOCUMENT_BUSY, "Statement of work");
  });

  /**
   * And the upload's **withdrawal**, which the matrix read off the decision's.
   *
   * One `offered` predicate closes all three of this screen's dialogs, so the
   * expression is shared — but each dialog reads a *different* action through
   * it (`document.upload_revision` off the record, the decision and the restore
   * off a revision row), and only a press proves this branch picks the right
   * one.
   */
  it("keeps a revision upload's failure when a refetch withdraws document.upload_revision", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await failARevisionUpload(user);

    documentRecords[DOCUMENT] = documentRead({
      id: DOCUMENT,
      title: DOCUMENT_TITLE,
      allowed_actions: documentActions({ "document.upload_revision": unauthorizedDoc() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_BUSY, "Statement of work");
  });

  /** Open r2's restore confirmation and fail it. */
  async function failARestore(user: ReturnType<typeof userEvent.setup>) {
    /* r2's own row: several revisions offer a restore, and the one this case is
       about is the one whose dialog names r2. */
    const row = (await screen.findByText("r2")).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Restore this revision" }));
    const dialog = await screen.findByRole("dialog", { name: /Restore r2/ });
    await user.click(within(dialog).getByRole("button", { name: /^Restore as/ }));
    await within(dialog).findByText(DOCUMENT_BUSY);
    return dialog;
  }

  it("keeps a restore's failure when the person presses Cancel", async () => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await failARestore(user);

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_BUSY, "Statement of work revision 2");
  });

  /** And the restore's withdrawal — the third action that `offered` resolves. */
  it("keeps a restore's failure when a refetch withdraws revision.restore", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await failARestore(user);

    /* r2 is the revision the dialog is open on, so its own row is where the
       withdrawal has to arrive — r3's restore is a different press. */
    revisions = revisionList({
      items: revisionList().items.map((item) =>
        item.revision_no === 2
          ? { ...item, allowed_actions: { ...item.allowed_actions, "revision.restore": unauthorizedDoc() } }
          : item,
      ),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    namedInNotice(DOCUMENT_BUSY, "Statement of work revision 2");
  });

  /* ------------------------------------------------------------------------ */
  /* The two removals that take the host away, once per **write**               */
  /* ------------------------------------------------------------------------ */

  /**
   * Four presses through three hooks, each resolving its own name — and the
   * matrix gave the whole screen one route cell, on the archive in the describe
   * below. A walk to a sibling document is a prop change (`:documentId` is a
   * prop on one mounted component) and leaving the record is an unmount; neither
   * had been pressed on an upload, a decision or a restore.
   */
  const presses: { what: string; label: string; press: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    {
      what: "a revision upload",
      label: DOCUMENT_TITLE,
      press: async (user) => {
        await user.click(await screen.findByRole("button", { name: "Upload new revision" }));
        const dialog = await screen.findByRole("dialog", { name: "Upload new revision" });
        await user.upload(
          within(dialog).getByLabelText(/file/i),
          new File([new Uint8Array([1, 2, 3])], "sow-v4.pdf", { type: "application/pdf" }),
        );
        await user.click(within(dialog).getByRole("button", { name: "Upload revision" }));
      },
    },
    {
      what: "an approval",
      label: REVISION,
      press: async (user) => {
        await user.click(await screen.findByRole("button", { name: "Approve" }));
        const dialog = await screen.findByRole("dialog", { name: /Approve r3/ });
        await user.click(within(dialog).getByRole("button", { name: "Record approval" }));
      },
    },
    {
      what: "a rejection",
      label: REVISION,
      press: async (user) => {
        await user.click(await screen.findByRole("button", { name: "Reject" }));
        const dialog = await screen.findByRole("dialog", { name: /Reject r3/ });
        await user.type(within(dialog).getByLabelText(/note/i), "Payment terms are still wrong.");
        await user.click(within(dialog).getByRole("button", { name: "Record rejection" }));
      },
    },
    {
      what: "a restore",
      label: "Statement of work revision 2",
      press: async (user) => {
        const row = (await screen.findByText("r2")).closest("li") as HTMLElement;
        await user.click(within(row).getByRole("button", { name: "Restore this revision" }));
        const dialog = await screen.findByRole("dialog", { name: /Restore r2/ });
        await user.click(within(dialog).getByRole("button", { name: /^Restore as/ }));
      },
    },
  ];

  for (const { what, label, press } of presses) {
    it(`reports ${what} to the shell when the screen walks to another document`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        (documentId: number) => <DocumentRecord projectId={PROJECT} documentId={documentId} />,
        `/projects/${PROJECT}/documents/${DOCUMENT}`,
        DOCUMENT,
        SIBLING_DOCUMENT,
        () => press(user),
      );

      outlivedInShell(DOCUMENT_BUSY, label);
    });

    it(`reports ${what} to the shell when the person leaves the record`, async () => {
      const user = userEvent.setup();
      await afterRemoval(
        gone(() => <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />),
        `/projects/${PROJECT}/documents/${DOCUMENT}`,
        true,
        false,
        () => press(user),
      );

      outlivedInShell(DOCUMENT_BUSY, label);
    });
  }
});

describe("The document record — an archive's failure outlives its control", () => {
  const record = (entry = `/projects/${PROJECT}/documents/${DOCUMENT}`) =>
    mount(<DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />, entry);

  /**
   * The record's fifth write, and the only one on this screen with no dialog:
   * Archive and Unarchive are one hook pressed straight from the header, so what
   * goes when the server withdraws the action is the **control**, and the notice
   * is a sibling of it inside the panel.
   *
   * The two presses are two different permissions (`document.archive` and
   * `document.unarchive`, §5.2) and the server offers exactly one of them at a
   * time, so each gets its own case rather than being read off the other's.
   *
   * `namedInRegion`, not `namedInNotice`: this is a single `WriteNotice` drawn in
   * place on a screen that is about one record, like the task record's own three,
   * and by design it renders no subject line — the region it sits in is the
   * record. That is the weaker claim of the two, and it is the honest one for
   * this shape.
   */
  it("keeps an archive's failure when a refetch withdraws document.archive", async () => {
    const user = userEvent.setup();
    const { client: queryClient } = record();
    await user.click(await screen.findByRole("button", { name: "Archive" }));
    await screen.findByText(DOCUMENT_BUSY);

    documentRecords[DOCUMENT] = documentRead({
      id: DOCUMENT,
      title: DOCUMENT_TITLE,
      allowed_actions: documentActions({ "document.archive": unauthorizedDoc() }),
    });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Archive" })).toBeNull());

    namedInRegion("region", "Document record", DOCUMENT_BUSY, DOCUMENT_TITLE);
  });

  it("keeps an unarchive's failure when a refetch withdraws document.unarchive", async () => {
    const user = userEvent.setup();
    /** An archived record: Unarchive is the one of the pair being offered. */
    const archived = (over = {}) =>
      documentRead({
        id: DOCUMENT,
        title: DOCUMENT_TITLE,
        archived_at: "2026-12-22T10:00:00+00:00",
        allowed_actions: documentActions({
          "document.archive": ineligibleDoc("DOCUMENT_ARCHIVED"),
          "document.unarchive": allowedDoc(),
          ...over,
        }),
      });
    documentRecords[DOCUMENT] = archived();
    const { client: queryClient } = record();

    await user.click(await screen.findByRole("button", { name: "Unarchive" }));
    await screen.findByText(DOCUMENT_BUSY);

    documentRecords[DOCUMENT] = archived({ "document.unarchive": unauthorizedDoc() });
    await refetch(queryClient);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Unarchive" })).toBeNull());

    namedInRegion("region", "Document record", DOCUMENT_BUSY, DOCUMENT_TITLE);
  });

  /**
   * The route change for this component — one mounted screen serves every
   * `:documentId`, so a walk to another document is a prop change and the
   * archive still out belongs to the record it named.
   */
  const pressArchive = (user: ReturnType<typeof userEvent.setup>) => async () => {
    await user.click(await screen.findByRole("button", { name: "Archive" }));
  };

  it("reports it to the shell when the screen walks to another document", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      (documentId: number) => <DocumentRecord projectId={PROJECT} documentId={documentId} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
      DOCUMENT,
      SIBLING_DOCUMENT,
      pressArchive(user),
    );

    // The shell's notice, which does name its subject: the record pressed on.
    outlivedInShell(DOCUMENT_BUSY, DOCUMENT_TITLE);
  });

  /**
   * And leaving the record with the archive still out — the unmount the matrix
   * had as `—¹` on the strength of "a panel that is the screen itself". That is
   * what makes the *withdrawal* cases above survivable; it is also exactly why
   * going back to the Documents tab takes the notice with it.
   */
  it("reports it to the shell when the person leaves the record", async () => {
    const user = userEvent.setup();
    await afterRemoval(
      gone(() => <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />),
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
      true,
      false,
      pressArchive(user),
    );

    outlivedInShell(DOCUMENT_BUSY, DOCUMENT_TITLE);
  });
});

/* A type-level reference so a renamed `ActionState` fails here too. */
export type _Action = ActionState;
