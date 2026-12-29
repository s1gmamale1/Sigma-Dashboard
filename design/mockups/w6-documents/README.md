# W6 Documents tab — mockup

**Label: Mocked.** Static HTML and CSS, no build step, no framework, no network assets, and no
JavaScript beyond the four-line theme switch the other mockups use. Every title, filename, SHA-256,
person, count, byte size and timestamp is fake placeholder data. **Nothing in here is built.**

Open [`index.html`](index.html) in a browser, or serve this folder
(`python3 -m http.server` from `design/mockups/`). It works over `file://` too.

## What it shows

| Frame | Width | What it is |
|---|---|---|
| Documents — list | 1440 | the tab's list: title, stored filename, latest revision, revision and decision counts, approval state, updated, author, per-row download/export |
| Document record | 1440 | one document's facts and its **revision history, newest first**, with the restored-from marker, each decision and its note, and the per-revision controls |
| Documents — 390 | 390 | the read-only compact shell (D10): list, approval state and a single-revision download, nothing else |
| States | 1440 | four refusals, each naming the limit or rule it was, plus the empty state |

## Rules it is drawn against

- `docs/plans/w6-documents.md` §5.1 (every field), §5.2 (`allowed_actions`), §5.3 (routes),
  §5.7 (download), §5.8 (archive and the ≤ 860 px read-only rule, D10), §8 (export), §11 (limits
  and the error codes a refusal names).
- Tuff Designs **Glass Console**: glass is chrome only — the floating topbar pill and the segmented
  tab rail — and every piece of data sits on an opaque 18 px card. The slow blurred aurora is
  decoration behind both and never carries text.
- **Numbers carry their context.** "r3 of 3", "3 revisions · 2 decided", "2 of 3 revisions",
  "1,210,112 bytes" — never a bare percentage, and never a count without the whole it is part of.
- **Every control shown is one the server would have published** in `allowed_actions`. On r2, which
  is both superseded and already decided, Approve and Reject are simply absent rather than disabled:
  §5.2 publishes `REVISION_NOT_LATEST` / `REVISION_ALREADY_DECIDED` there. On the archived row only
  Unarchive and Download appear, because every other write would be 409 `DOCUMENT_ARCHIVED`.
- `original_filename` is **escaped text** (decision D8), never a link target, a path or markup.
- No inline preview — Spec-only in W6 (§15).

## Not Vellum

The brief asked for the Vellum desktop app first, so it was tried first. The app was launched for
this job against its own document (a `w6.pen` in the worker's own scratch area, not committed here —
it is named rather than linked because it lives outside this repository), and the bridge could not be
reached: its MCP transport answers `failed to connect to running Pencil app: vellum after 3 retries`,
and `get_app_state` needs a document open in a live editor to answer at all. No frame was ever
placed.

That is the smaller half of the reason. Vellum exports **PNG frames**; this deliverable is the static
HTML and CSS a frontend worker hands to the next person, which Vellum does not emit. So the page
above is hand-authored, and it would have been hand-authored off a Vellum frame too.
