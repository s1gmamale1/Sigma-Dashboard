/**
 * Synthetic delivery payloads, typed from the contract.
 *
 * Every fixture is annotated with its `@contracts/api` type, so a field the
 * backend renames or drops fails `npm run typecheck` here as well as at the call
 * sites — which is the whole point of adopting the generated types.
 *
 * These are test doubles and live under `src/test/`: nothing in `src/lib` or
 * `src/components` imports them, so no screen can ever render an invented
 * project, task or review.
 */
import type {
  ActionState,
  ActivityList,
  IconDetail,
  MemberList,
  MilestoneList,
  ProgressOut,
  ProjectActions,
  ProjectDetail,
  ProjectList,
  ProjectSummary,
  ReviewList,
  TaskActions,
  TaskDetail,
  TaskRefs,
} from "../lib/deliveryApi";

/** `{data, meta, error}` exactly, which is the only envelope the transport reads. */
export function envelope(data: unknown, meta: Record<string, unknown> = {}) {
  return { data, meta, error: null };
}

export function deliveryError(code: string, message: string, details?: Record<string, unknown>) {
  return { data: null, meta: {}, error: { code, message, ...(details ? { details } : {}) } };
}

export function allowed(eligible: boolean | null = true): ActionState {
  return { authorized: true, eligible, reason: null };
}

/** `authorized: false` always carries `reason: null` — the contract forbids more. */
export function unauthorized(): ActionState {
  return { authorized: false, eligible: false, reason: null };
}

export function ineligible(reason: ActionState["reason"]): ActionState {
  return { authorized: true, eligible: false, reason };
}

export const projectActions = (over: Partial<ProjectActions> = {}): ProjectActions => ({
  "icon.upload": allowed(),
  "member.add": allowed(),
  "milestone.create": allowed(),
  "project.update": allowed(),
  "repo_link.create": allowed(),
  "scope.baseline_set": allowed(null),
  "task.create": allowed(),
  ...over,
});

export const taskActions = (over: Partial<TaskActions> = {}): TaskActions => ({
  "task.accept": allowed(),
  "task.commit": allowed(),
  "task.reopen": allowed(),
  "task.submit": allowed(),
  "task.uncommit": allowed(),
  "task.update": allowed(),
  ...over,
});

const ANNA = { user_id: 4, username: "anna.k", display_name: "Anna Karimova" };
const DAVRON = { user_id: 7, username: "davron.s", display_name: "Davron Saidov" };

export function projectSummary(over: Partial<ProjectSummary> = {}): ProjectSummary {
  return {
    id: 12,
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
  };
}

export function projectList(over: Partial<ProjectList> = {}): ProjectList {
  const items = over.items ?? [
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
  ];
  return {
    items,
    total: items.length,
    allowed_actions: { "project.create": allowed() },
    ...over,
  };
}

export function iconDetail(over: Partial<IconDetail> = {}): IconDetail {
  return {
    byte_size: 18_432,
    content_type: "image/png",
    height: 256,
    width: 256,
    sha256: "0".repeat(64),
    updated_at: "2026-12-01T09:00:00Z",
    version: 2,
    allowed_actions: { "icon.delete": allowed() },
    ...over,
  };
}

export function projectDetail(over: Partial<ProjectDetail> = {}): ProjectDetail {
  const { id, slug, name, description, status, archived_at, created_at, updated_at, version, created_by, created_by_user_id, managers, my_authority, counts, allowed_actions } = projectSummary();
  return {
    id, slug, name, description, status, archived_at, created_at, updated_at, version,
    created_by, created_by_user_id, managers, my_authority, counts, allowed_actions,
    icon: iconDetail(),
    ...over,
  };
}

export function progressOut(over: Partial<ProgressOut> = {}): ProgressOut {
  return {
    project_id: 12,
    ratio: { numerator: 120, denominator: 260 },
    complete: false,
    committed_weight: 260,
    accepted_weight: 120,
    committed_task_count: 26,
    accepted_task_count: 11,
    baseline: {
      sequence: 2,
      committed_weight: 220,
      committed_task_count: 22,
      created_at: "2026-11-02T10:00:00Z",
      created_by: { ...ANNA },
    },
    original_baseline: {
      sequence: 1,
      committed_weight: 180,
      committed_task_count: 18,
      created_at: "2026-09-20T10:00:00Z",
      created_by: { ...ANNA },
    },
    scope_delta: { task_count: 4, weight: 40 },
    // Offsetting changes can leave `scope_delta` at zero while work really did
    // move, which is why the screens read `scope_changes` as well.
    scope_changes: {
      total: 7,
      committed_weight_added: 70,
      committed_weight_removed: 30,
      weight_changed_count: 2,
      last_at: "2026-12-18T15:20:00Z",
    },
    uncommitted: { task_count: 12, weight: 95 },
    reopens: {
      total: 2,
      tasks: [],
    },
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
    ...over,
  };
}

export function milestoneList(over: Partial<MilestoneList> = {}): MilestoneList {
  const items = over.items ?? [
    {
      id: 51,
      project_id: 12,
      title: "Attendance rebuild",
      description: "Daily marks, chase states and the weekly summary.",
      due_date: "2027-01-30",
      sort_order: 1,
      status: "open" as const,
      created_at: "2026-09-20T10:00:00Z",
      updated_at: "2026-12-10T10:00:00Z",
      version: 4,
      rollup: { committed_weight: 120, accepted_weight: 80, committed_task_count: 12, accepted_task_count: 8, complete: false },
      allowed_actions: { "milestone.update": allowed(), "milestone.delete": ineligible("MILESTONE_NOT_EMPTY") },
    },
    {
      id: 52,
      project_id: 12,
      title: "Parent notifications",
      description: "",
      due_date: null,
      sort_order: 2,
      status: "open" as const,
      created_at: "2026-10-02T10:00:00Z",
      updated_at: "2026-11-28T10:00:00Z",
      version: 1,
      rollup: { committed_weight: 60, accepted_weight: 40, committed_task_count: 6, accepted_task_count: 3, complete: false },
      allowed_actions: { "milestone.update": allowed(), "milestone.delete": allowed() },
    },
  ];
  return { items, total: items.length, ...over };
}

export function memberList(over: Partial<MemberList> = {}): MemberList {
  const items = over.items ?? [
    {
      id: 31, user_id: ANNA.user_id, username: ANNA.username, display_name: ANNA.display_name,
      kind: "manager" as const, account_role: "manager" as const, version: 2,
      created_at: "2026-09-14T08:14:00Z",
      allowed_actions: { "member.update": allowed(), "member.delete": ineligible("LAST_MANAGER") },
    },
    {
      id: 32, user_id: DAVRON.user_id, username: DAVRON.username, display_name: DAVRON.display_name,
      kind: "member" as const, account_role: "viewer" as const, version: 1,
      created_at: "2026-09-16T08:14:00Z",
      allowed_actions: { "member.update": allowed(), "member.delete": ineligible("MEMBER_HAS_TASKS") },
    },
  ];
  return { items, total: items.length, ...over };
}

export function taskRefs(over: Partial<TaskRefs> = {}): TaskRefs {
  return {
    id: 301,
    project_id: 12,
    milestone_id: 51,
    milestone: { id: 51, title: "Attendance rebuild" },
    title: "Daily attendance marks",
    description: "One row per student per shift, with a chase state.",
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
    allowed_actions: taskActions(),
    allowed_status_targets: [],
    editable_fields: ["title", "description", "assignee_user_id", "milestone_id"],
    ...over,
  };
}

export function taskList(over: Partial<import("../lib/deliveryApi").TaskList> = {}) {
  const items = over.items ?? [
    taskRefs({ id: 301, status: "todo", committed: false, submitted_at: null, submitted_by: null, submitted_by_user_id: null, allowed_status_targets: ["in_progress"] }),
    taskRefs({ id: 302, title: "Chase state transitions", status: "in_progress", allowed_status_targets: ["todo"] }),
    taskRefs({ id: 303, title: "Weekly summary export", status: "in_review" }),
    taskRefs({
      id: 304, title: "Student roster import", status: "accepted",
      accepted_at: "2026-12-19T16:10:00Z", accepted_by_user_id: ANNA.user_id, accepted_by: { ...ANNA },
      allowed_actions: taskActions({ "task.accept": ineligible("TASK_NOT_IN_REVIEW"), "task.update": ineligible("WEIGHT_IMMUTABLE") }),
    }),
  ];
  return { items, total: items.length, ...over };
}

export function taskDetail(over: Partial<TaskDetail> = {}): TaskDetail {
  return {
    ...taskRefs(),
    history: [
      {
        id: 901, project_id: 12, task_id: 301, kind: "reopened",
        actor_user_id: ANNA.user_id, actor: { ...ANNA },
        from_status: "accepted", to_status: "in_progress",
        from_weight: null, to_weight: null, committed_weight_after: 260,
        reason: "Attendance export was missing the chase column.",
        created_at: "2026-12-15T12:00:00Z", task_title: "Daily attendance marks",
      },
    ],
    history_total: 1,
    ...over,
  };
}

export function activityList(over: Partial<ActivityList> = {}): ActivityList {
  const items = over.items ?? [
    {
      id: 902, project_id: 12, task_id: 302, kind: "task_committed" as const,
      actor_user_id: ANNA.user_id, actor: { ...ANNA },
      from_status: null, to_status: null, from_weight: null, to_weight: 13,
      committed_weight_after: 260, reason: "Agreed at the December scope review.",
      created_at: "2026-12-18T15:20:00Z", task_title: "Chase state transitions",
    },
    {
      id: 903, project_id: 12, task_id: null, kind: "baseline_set" as const,
      actor_user_id: ANNA.user_id, actor: { ...ANNA },
      from_status: null, to_status: null, from_weight: null, to_weight: null,
      committed_weight_after: 220, reason: "Baseline 2 after the November re-plan.",
      created_at: "2026-11-02T10:00:00Z", task_title: null,
    },
  ];
  return { items, total: items.length, ...over };
}

export function reviewList(over: Partial<ReviewList> = {}): ReviewList {
  const items = over.items ?? [
    {
      project: { id: 12, slug: "academy-platform", name: "Academy Platform" },
      task: taskRefs({ id: 303, title: "Weekly summary export" }),
      waiting_since: "2026-12-22T09:30:00Z",
    },
    {
      project: { id: 18, slug: "parent-portal", name: "Parent Portal" },
      task: taskRefs({
        id: 410, project_id: 18, title: "Guardian login", milestone: null, milestone_id: null,
        allowed_actions: taskActions({ "task.accept": ineligible("SELF_ACCEPTANCE_FORBIDDEN") }),
      }),
      waiting_since: "2026-12-26T14:05:00Z",
    },
  ];
  return {
    items,
    total: items.length,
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
    ...over,
  };
}

/** A canned `ScopeEventItem`, for a screen that needs one row and no list. */
export function scopeEvent(over: Partial<ActivityList["items"][number]> = {}): ActivityList["items"][number] {
  return { ...activityList().items[0], ...over };
}
