/**
 * Explicit test-only delivery payloads for the rendered visual check.
 *
 * Never imported by the app and never used as fallback data: these exist so the
 * contrast/overflow run can drive the W5 delivery screens (portfolio, project
 * overview, board, task record, milestones, activity, reviews) in a real browser
 * without a backend.
 *
 * They mirror `src/test/deliveryFixtures.ts`, which is typed against the
 * generated contract, with longer strings where a screen needs to be checked for
 * clipping and wrapping. `PROJECT_ID` is numeric because the routes parse the
 * path id with `parseRecordId` and a non-numeric one is a 404 by design.
 */

export const PROJECT_ID = 12;

const ANNA = { user_id: 4, username: "anna.k", display_name: "Anna Karimova" };
const DAVRON = { user_id: 7, username: "davron.s", display_name: "Davron Saidov" };

const allowed = (eligible = true) => ({ authorized: true, eligible, reason: null });
const ineligible = (reason) => ({ authorized: true, eligible: false, reason });

const projectActions = (over = {}) => ({
  "icon.upload": allowed(),
  "member.add": allowed(),
  "milestone.create": allowed(),
  "project.update": allowed(),
  "repo_link.create": allowed(),
  "scope.baseline_set": allowed(null),
  "task.create": allowed(),
  ...over,
});

/* Eligibility is derived from the row's own status and commitment, the way the
   route derives it: a fixture that offers `task.submit` on an accepted task
   renders a control the real API would refuse, which is exactly the kind of
   thing a rendered pass is supposed to catch. */
const taskActions = (status = "in_review", committed = true, over = {}) => ({
  "task.accept": status === "in_review" ? allowed() : ineligible("TASK_NOT_IN_REVIEW"),
  "task.commit": committed ? ineligible("TASK_ALREADY_COMMITTED") : allowed(),
  "task.reopen": status === "accepted" ? allowed() : ineligible("TASK_NOT_ACCEPTED"),
  "task.submit":
    status === "todo" || status === "in_progress" ? allowed() : ineligible("TASK_NOT_IN_PROGRESS"),
  "task.uncommit": committed ? allowed() : ineligible("TASK_NOT_COMMITTED"),
  "task.update": status === "accepted" ? ineligible("WEIGHT_IMMUTABLE") : allowed(),
  ...over,
});

const projectSummary = (over = {}) => ({
  id: PROJECT_ID,
  slug: "academy-platform",
  name: "Academy Platform",
  description: "Student records, attendance and the parent portal.",
  status: "active",
  archived_at: null,
  created_at: "2026-09-14T08:12:00Z",
  updated_at: "2026-12-20T11:40:00Z",
  version: 9,
  created_by_user_id: ANNA.user_id,
  created_by: { ...ANNA },
  managers: [{ ...ANNA, member_id: 31, member_version: 2 }],
  my_authority: "manager",
  counts: { milestones: 4, tasks: 38, committed_tasks: 26, members: 6 },
  progress: { ratio: { numerator: 120, denominator: 260 }, complete: false },
  allowed_actions: projectActions(),
  ...over,
});

const iconDetail = {
  byte_size: 18_432,
  content_type: "image/png",
  height: 256,
  width: 256,
  sha256: "0".repeat(64),
  updated_at: "2026-12-01T09:00:00Z",
  version: 2,
  allowed_actions: { "icon.delete": allowed() },
};

const taskRefs = (over = {}) => ({
  id: 301,
  project_id: PROJECT_ID,
  milestone_id: 51,
  milestone: { id: 51, title: "Attendance rebuild" },
  title: "Daily attendance marks",
  description: "One row per student per shift, with a chase state and the reason the mark was changed.",
  status: "in_review",
  weight: 13,
  committed: true,
  reopen_count: 1,
  assignee_user_id: DAVRON.user_id,
  assignee: { ...DAVRON },
  submitted_at: "2026-12-22T09:30:00Z",
  submitted_by_user_id: DAVRON.user_id,
  submitted_by: { ...DAVRON },
  accepted_at: null,
  accepted_by_user_id: null,
  accepted_by: null,
  created_at: "2026-10-01T09:00:00Z",
  updated_at: "2026-12-22T09:30:00Z",
  version: 6,
  allowed_status_targets: [],
  editable_fields: ["title", "description", "assignee_user_id", "milestone_id"],
  ...over,
  /* After the override, so the actions match the status the row ended up with.
     An explicit `allowed_actions` in `over` still wins. */
  allowed_actions:
    over.allowed_actions ??
    taskActions(over.status ?? "in_review", over.committed ?? true),
});

/* One card per column, plus the long title a column has to wrap rather than
   clip, which is the point of looking at this screen in a browser. */
const BOARD_TASKS = [
  taskRefs({ id: 301, status: "todo", committed: false, submitted_at: null, submitted_by: null, submitted_by_user_id: null, allowed_status_targets: ["in_progress"] }),
  taskRefs({
    id: 305,
    title: "Reconcile guardian payment history against the attendance ledger",
    status: "todo",
    weight: 21,
    committed: false,
    reopen_count: 0,
    submitted_at: null,
    submitted_by: null,
    submitted_by_user_id: null,
    allowed_status_targets: ["in_progress"],
  }),
  taskRefs({ id: 302, title: "Chase state transitions", status: "in_progress", allowed_status_targets: ["todo"] }),
  taskRefs({ id: 303, title: "Weekly summary export", status: "in_review" }),
  taskRefs({
    id: 304,
    title: "Student roster import",
    status: "accepted",
    accepted_at: "2026-12-19T16:10:00Z",
    accepted_by_user_id: ANNA.user_id,
    accepted_by: { ...ANNA },
    allowed_actions: taskActions("accepted", true),
  }),
];

const historyEvent = {
  id: 901,
  project_id: PROJECT_ID,
  task_id: 301,
  kind: "reopened",
  actor_user_id: ANNA.user_id,
  actor: { ...ANNA },
  from_status: "accepted",
  to_status: "in_progress",
  from_weight: null,
  to_weight: null,
  committed_weight_after: 260,
  reason: "Attendance export was missing the chase column, so the weekly summary under-counted follow-ups.",
  created_at: "2026-12-15T12:00:00Z",
  task_title: "Daily attendance marks",
};

/**
 * Every delivery read the checked routes make, keyed by the path under
 * `/api/v1/platform`. Keys are whole pathnames: `/projects/12` must not answer
 * for `/projects/12/progress`.
 */
/* A real 64x64 PNG. The icon route answers bytes, not JSON: fulfilling it from
   the payload map handed the `<img>` an application/json blob, which is what
   drew the browser's broken-image glyph in the workspace header. */
export const iconPngBase64 =
  "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAC70lEQVR42uXbVVOVYRTF8X2N3d3dnXR3d3d3pwH60Uzs7iAURFAUBFRguR88Z4ZhOMp44QDrYn2A3//mfd6LLXYXIXYXRmVO06jMbRqReY0jMr9xWBacH5aF537KIt3isz9kidmZ77JUt6xhSJbXD2FF/SBW1g1ilW517QDW1Axgbc03rKs268f6qn5sqOrDxso+bKr4is26LeVfsFW3rawX281Ke7Gj5DN26nYVf8Ju3Z6iHuwt7MG+wm7sL+jGgYKPOJhv1oVDeV04nPsBR3RHczpxTHc8uxMnsjvkZFaHnMp8P7bTGe/EXueQ3i6Oae3ilNYmzqlt4pLaKq4preKW0iLuyS0yVTwUD8VD8ZiGeCgeCh+b4qF4/A3vnqQB/oLHDMZD8VA8bOE9kt4KAx6Kx2R4z0QNQIKH4jER75X4RpjwUDzG470TNAAZHoqHFe+T8FoY8VA8DN43XgPMgk/dv+Bh8H5xr4QVD8XD3wSwvPAY8QiIfSnW5y0j/ncAy9ueEY/AmBcyXX9s/gceQdEagBiP4OjnEGZ8SJQGYMaHmgDM+LDIZxBmfLgJwIyPiHgKYcZHhmsAZnxU+BMTgBcfFaYBmPHRYY8hzPiYUA3AjI8NfQRhxseFaABmfHzwQwgzPsEEYMYnBj2AMOOTTABmfHLgfQ1AjE8O0ADM+BQTgBmf6n8PwoxPMwGY8el+dyHM+AwTgBmf6XsHwozP8tEAzPhsn9sQZnyOtwZgxud63zIBePG5XhqAGZ/ndRPCjM/31ADM+AKPGxBmfKEJwIwvctcAzPhi92aI5dKCEl/i1izWMxNGPEpdr4v1xoYRjzJrAFI8ylyuifW6ihGPchNg3GkZHb7C+aqMv6tjwsPgK02ACXd1VPgqpysy2VEhDb7aUQPYOCqkwNc4XhabF5UM+FoHDWDrotJyWjar8XUOl+RPeLGels30T50tfL29BpgCXsx1lbmvMTNnJubSYjr+2Ji3vXnemhfeVPANul8PWjeS3ElUCgAAAABJRU5ErkJggg==";

export const deliveryPayloads = {
  "/projects": {
    items: [
      projectSummary(),
      projectSummary({
        id: 18,
        slug: "parent-portal",
        name: "Parent Portal",
        description: "Payment history and attendance for guardians.",
        version: 3,
        my_authority: "member",
        counts: { milestones: 2, tasks: 11, committed_tasks: 11, members: 3 },
        progress: { ratio: { numerator: 44, denominator: 44 }, complete: true },
        managers: [{ ...DAVRON, member_id: 44, member_version: 1 }],
        created_by: { ...DAVRON },
        created_by_user_id: DAVRON.user_id,
      }),
      projectSummary({
        id: 23,
        slug: "inspection-readiness-and-document-trail",
        name: "Inspection readiness and the document trail",
        description:
          "A deliberately long project name and description, so the portfolio card is checked for wrapping rather than clipping at every width.",
        version: 1,
        my_authority: "none",
        counts: { milestones: 0, tasks: 0, committed_tasks: 0, members: 1 },
        progress: { ratio: { numerator: 0, denominator: 0 }, complete: false },
        managers: [],
        allowed_actions: projectActions({ "project.update": { authorized: false, eligible: false, reason: null } }),
      }),
    ],
    total: 3,
    allowed_actions: { "project.create": allowed() },
  },
  [`/projects/${PROJECT_ID}`]: {
    ...projectSummary(),
    icon: iconDetail,
  },
  [`/projects/${PROJECT_ID}/progress`]: {
    project_id: PROJECT_ID,
    ratio: { numerator: 120, denominator: 260 },
    complete: false,
    committed_weight: 260,
    accepted_weight: 120,
    committed_task_count: 26,
    accepted_task_count: 11,
    baseline: { sequence: 2, committed_weight: 220, committed_task_count: 22, created_at: "2026-11-02T10:00:00Z", created_by: { ...ANNA } },
    original_baseline: { sequence: 1, committed_weight: 180, committed_task_count: 18, created_at: "2026-09-20T10:00:00Z", created_by: { ...ANNA } },
    scope_delta: { task_count: 4, weight: 40 },
    scope_changes: { total: 7, committed_weight_added: 70, committed_weight_removed: 30, weight_changed_count: 2, last_at: "2026-12-18T15:20:00Z" },
    uncommitted: { task_count: 12, weight: 95 },
    reopens: { total: 2, tasks: [] },
    by_status: [
      { status: "todo", task_count: 9, weight: 70, committed_weight: 60 },
      { status: "in_progress", task_count: 6, weight: 55, committed_weight: 50 },
      { status: "in_review", task_count: 4, weight: 35, committed_weight: 30 },
      { status: "accepted", task_count: 11, weight: 120, committed_weight: 120 },
    ],
    milestones: [
      { milestone_id: 51, committed_weight: 120, accepted_weight: 80, committed_task_count: 12, accepted_task_count: 8, complete: false },
      { milestone_id: 52, committed_weight: 60, accepted_weight: 40, committed_task_count: 6, accepted_task_count: 3, complete: false },
    ],
    accepted_trend: [
      { week_start: "2026-12-07", accepted_weight: 25 },
      { week_start: "2026-12-14", accepted_weight: 40 },
    ],
  },
  [`/projects/${PROJECT_ID}/milestones`]: {
    items: [
      {
        id: 51,
        project_id: PROJECT_ID,
        title: "Attendance rebuild",
        description: "Daily marks, chase states and the weekly summary.",
        due_date: "2027-01-30",
        sort_order: 1,
        status: "open",
        created_at: "2026-09-20T10:00:00Z",
        updated_at: "2026-12-10T10:00:00Z",
        version: 4,
        rollup: { committed_weight: 120, accepted_weight: 80, committed_task_count: 12, accepted_task_count: 8, complete: false },
        allowed_actions: { "milestone.update": allowed(), "milestone.delete": ineligible("MILESTONE_NOT_EMPTY") },
      },
      {
        id: 52,
        project_id: PROJECT_ID,
        title: "Parent notifications",
        description: "",
        due_date: null,
        sort_order: 2,
        status: "open",
        created_at: "2026-10-02T10:00:00Z",
        updated_at: "2026-11-28T10:00:00Z",
        version: 1,
        rollup: { committed_weight: 60, accepted_weight: 40, committed_task_count: 6, accepted_task_count: 3, complete: false },
        allowed_actions: { "milestone.update": allowed(), "milestone.delete": allowed() },
      },
    ],
    total: 2,
  },
  [`/projects/${PROJECT_ID}/members`]: {
    items: [
      {
        id: 31, user_id: ANNA.user_id, username: ANNA.username, display_name: ANNA.display_name,
        kind: "manager", account_role: "manager", version: 2, created_at: "2026-09-14T08:14:00Z",
        allowed_actions: { "member.update": allowed(), "member.delete": ineligible("LAST_MANAGER") },
      },
      {
        id: 32, user_id: DAVRON.user_id, username: DAVRON.username, display_name: DAVRON.display_name,
        kind: "member", account_role: "viewer", version: 1, created_at: "2026-09-16T08:14:00Z",
        allowed_actions: { "member.update": allowed(), "member.delete": ineligible("MEMBER_HAS_TASKS") },
      },
    ],
    total: 2,
  },
  [`/projects/${PROJECT_ID}/member-candidates`]: {
    items: [{ user_id: 9, username: "nigora.t", display_name: "Nigora Tursunova", role: "viewer", active: true }],
    total: 1,
  },
  [`/projects/${PROJECT_ID}/activity`]: {
    items: [
      {
        id: 902, project_id: PROJECT_ID, task_id: 302, kind: "task_committed",
        actor_user_id: ANNA.user_id, actor: { ...ANNA },
        from_status: null, to_status: null, from_weight: null, to_weight: 13,
        committed_weight_after: 260, reason: "Agreed at the December scope review.",
        created_at: "2026-12-18T15:20:00Z", task_title: "Chase state transitions",
      },
      {
        id: 903, project_id: PROJECT_ID, task_id: null, kind: "baseline_set",
        actor_user_id: ANNA.user_id, actor: { ...ANNA },
        from_status: null, to_status: null, from_weight: null, to_weight: null,
        committed_weight_after: 220, reason: "Baseline 2 after the November re-plan.",
        created_at: "2026-11-02T10:00:00Z", task_title: null,
      },
      { ...historyEvent, id: 904 },
    ],
    total: 3,
  },
  [`/projects/${PROJECT_ID}/tasks`]: { items: BOARD_TASKS, total: BOARD_TASKS.length },
  [`/projects/${PROJECT_ID}/tasks/301`]: { ...taskRefs(), history: [historyEvent], history_total: 1 },
  "/reviews": {
    items: [
      {
        project: { id: PROJECT_ID, slug: "academy-platform", name: "Academy Platform" },
        task: taskRefs({ id: 303, title: "Weekly summary export" }),
        waiting_since: "2026-12-22T09:30:00Z",
      },
      {
        project: { id: 18, slug: "parent-portal", name: "Parent Portal" },
        task: taskRefs({
          id: 410, project_id: 18, title: "Guardian login", milestone: null, milestone_id: null,
          allowed_actions: taskActions("in_review", true, { "task.accept": ineligible("SELF_ACCEPTANCE_FORBIDDEN") }),
        }),
        waiting_since: "2026-12-26T14:05:00Z",
      },
    ],
    total: 2,
    submitters: [{ ...DAVRON, count: 2 }],
    submitters_total: 1,
    summary: {
      project_count: 2,
      total_weight: 26,
      reopened_count: 1,
      self_submitted_count: 1,
      oldest_submitted_at: "2026-12-22T09:30:00Z",
      median_wait_seconds: 320_400,
      age_buckets: [
        { key: "under_1d", count: 0, min_seconds: 0, max_seconds: 86_400 },
        { key: "1d_to_3d", count: 1, min_seconds: 86_400, max_seconds: 259_200 },
        { key: "3d_to_7d", count: 1, min_seconds: 259_200, max_seconds: 604_800 },
        { key: "over_7d", count: 0, min_seconds: 604_800, max_seconds: null },
      ],
    },
  },
};
