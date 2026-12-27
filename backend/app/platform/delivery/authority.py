"""Two predicate families, kept apart (plan §6.2).

The obvious risk is a second implementation of "can this actor accept this task"
drifting from the first. The *less* obvious risk, and the more damaging one, is unifying
too much: W4's write path deliberately separates **authorization** from **state**, and
collapsing them would break replay.

`authorize_task_patch` says so in its own docstring — "Authorization only: no version
check, no status check. A replay legitimately holds a stale version, and the state it
describes has already been committed" — and `authorize_attempt` repeats it for every
route. If a read model's capability map reused one merged predicate and the replay gate
called it, a retried `submit` whose first attempt succeeded would be refused
`INVALID_TRANSITION`, and a client that lost a response could never recover it. The same
collapse would break "a stale `If-Match` is reported **before** any business refusal".

So the split here is structural, not a convention:

1. ``authorize_*(actor, authority, facts) -> bool`` — pure authorization. Account tier,
   area, project authority, task assignment. **No status, no version, ever.**
2. ``eligible_*(facts) -> str | None`` — state eligibility, returning the exact stable
   `error.code` the write would answer with, or `None` when the write would get through.
   Status transitions, self-acceptance, last manager, non-empty milestone,
   already-committed scope.

Read models call *both*, independently, and publish the two booleans of §6.1. That is the
only place the two are combined, and it is combined into a *response*, never into a
decision. The write path keeps its own guards inside conditional `UPDATE` predicates —
which is what makes them race-proof — so nothing here is on a write's critical path and
no replay gate can reach an `eligible_*`.

Every predicate takes **preloaded facts**, never a `Session`. Pure functions cannot query,
and that is the point: the caller decides how the facts were fetched, so a write fetches
them under its locks and a read model fetches them in a batch.
"""

from dataclasses import dataclass

from ...permissions import can_access_area
from .schemas import ActionState

#: The two edges a `PATCH` may drive, mirroring `_PATCH_EDGES` in `tasks.py`. Everything
#: else is submit/accept/reopen, which record who did it.
PATCH_EDGES: frozenset[tuple[str, str]] = frozenset(
    {("todo", "in_progress"), ("in_progress", "todo")}
)

#: Manager-only `PATCH task` fields, mirroring `MANAGER_ONLY_TASK_FIELDS`.
MANAGER_ONLY_FIELDS: tuple[str, ...] = ("title", "weight", "milestone_id", "assignee_user_id")

#: Every patchable field, in the order `editable_fields` publishes them.
EDITABLE_FIELD_ORDER: tuple[str, ...] = (
    "title",
    "weight",
    "milestone_id",
    "assignee_user_id",
    "description",
    "status",
)

MANAGER_AUTHORITIES = ("admin", "manager")


@dataclass(frozen=True)
class Actor:
    """**Identity**, not just a tier: self-acceptance, assignment and "the submitter
    cannot accept" are all comparisons against the actor's *id*."""

    user_id: int
    role: str


@dataclass(frozen=True)
class TaskFacts:
    """Four columns on the task row the page already fetched — no query at all."""

    status: str
    committed: bool
    assignee_user_id: int | None
    submitted_by_user_id: int | None


def task_facts(task) -> TaskFacts:
    return TaskFacts(
        status=task.status,
        committed=task.committed,
        assignee_user_id=task.assignee_user_id,
        submitted_by_user_id=task.submitted_by_user_id,
    )


# --------------------------------------------------------------------------- #
# Family 1: authorization. Role, area, project authority, assignment. Never state.
# --------------------------------------------------------------------------- #


def _writes_projects(actor: Actor) -> bool:
    """The area half: `projects` is `read`+`write` for `admin` and `manager`, `read`
    only for `viewer` (`backend/app/permissions.py`)."""
    return can_access_area(actor.role, "projects", write=True)


def authorize_project_create(actor: Actor) -> bool:
    """Depends on the caller's account tier alone, so it is computable without touching
    the (possibly empty) page."""
    return _writes_projects(actor)


def authorize_project_write(actor: Actor, authority: str) -> bool:
    """The shape every project-scoped write but `task.update`/`task.submit` takes: the
    area's write authority, then `admin` or `manager` **object** authority."""
    return _writes_projects(actor) and authority in MANAGER_AUTHORITIES


def authorize_task_update(actor: Actor, authority: str, facts: TaskFacts) -> bool:
    """`PATCH task` gates on the area's *read* authority, because an assignee with no
    area write must still be able to update their own work; it then authorizes at the
    object level by assignment (`tasks.py` `authorize_task_patch`)."""
    if authority in MANAGER_AUTHORITIES:
        return True
    return facts.assignee_user_id == actor.user_id


def authorize_task_submit(actor: Actor, authority: str, facts: TaskFacts) -> bool:
    """Admin, PM, or the assignee — nothing else (`tasks.py` `authorize_task_submit`)."""
    return authority in MANAGER_AUTHORITIES or facts.assignee_user_id == actor.user_id


def authorized_task_fields(actor: Actor, authority: str, facts: TaskFacts) -> tuple[str, ...]:
    """The fields authority alone permits, before any state filtering.

    A member-authority assignee may send `description` and `status` and nothing else;
    `authorize_task_patch` refuses a manager-only field with `422 FIELD_NOT_PERMITTED`
    *before* the handler body runs.
    """
    if not authorize_task_update(actor, authority, facts):
        return ()
    if authority in MANAGER_AUTHORITIES:
        return EDITABLE_FIELD_ORDER
    return ("description", "status")


# --------------------------------------------------------------------------- #
# Family 2: state eligibility. Returns the exact code the write would answer with.
#
# Called by read models only. The write path keeps its guards inside its conditional
# UPDATE predicates, where no interleaving can slip past them — these mirror those
# predicates for display, and §6.4's identity test is what keeps the two in step.
# --------------------------------------------------------------------------- #


def eligible_task_submit(facts: TaskFacts) -> str | None:
    """Only an `in_progress` task may be submitted (`tasks.py` submit's `extra_where`)."""
    return None if facts.status == "in_progress" else "INVALID_TRANSITION"


def eligible_task_accept(actor: Actor, facts: TaskFacts) -> str | None:
    """Accept requires `in_review`, and the submitter may never accept their own work.

    **Self-acceptance is classified first, and unconditionally** — mirroring the handler,
    which checks `task.submitted_by_user_id == ctx.actor.id` before it looks at the status
    (`delivery/tasks.py` accept's refusal branch). The case that makes the order observable
    is a task somebody else has already **accepted**: `accept` does not clear
    `submitted_by_user_id`, so the original submitter reading that row is told
    `SELF_ACCEPTANCE_FORBIDDEN`, not `TASK_NOT_IN_REVIEW`. Checking status first reported
    the wrong code there, which is the exact-reason contract broken.

    A task with no submitter at all (`submitted_by_user_id is None`) never matches the
    actor's id, so it still reports `TASK_NOT_IN_REVIEW`.
    """
    if facts.submitted_by_user_id == actor.user_id:
        return "SELF_ACCEPTANCE_FORBIDDEN"
    if facts.status != "in_review":
        return "TASK_NOT_IN_REVIEW"
    return None


def eligible_task_reopen(facts: TaskFacts) -> str | None:
    """Only a submitted or accepted task may be reopened."""
    return None if facts.status in ("in_review", "accepted") else "INVALID_TRANSITION"


def eligible_task_commit(facts: TaskFacts) -> str | None:
    """A no-op repeat is a conflict, not a silent success."""
    return "SCOPE_UNCHANGED" if facts.committed else None


def eligible_task_uncommit(facts: TaskFacts) -> str | None:
    """`CANNOT_UNCOMMIT_ACCEPTED` is checked *before* the conditional update, so an
    accepted committed task reports it rather than `SCOPE_UNCHANGED`.

    These two refusals can never both apply: the first needs `committed = true` and the
    second needs `committed = false`, so unlike `task.accept` and `member.delete` there is
    no precedence to get wrong. An **accepted but uncommitted** task is the case that
    looks like an overlap and is not — the handler's guard requires the row to be
    committed, so it falls through to `SCOPE_UNCHANGED`, and so does this.
    """
    if facts.committed and facts.status == "accepted":
        return "CANNOT_UNCOMMIT_ACCEPTED"
    return None if facts.committed else "SCOPE_UNCHANGED"


def eligible_milestone_delete(task_count: int) -> str | None:
    """Emptiness is about **all** tasks, not committed ones."""
    return "MILESTONE_NOT_EMPTY" if task_count else None


def eligible_member_delete(kind: str, manager_count: int, assigned_task_count: int) -> str | None:
    """`LAST_MANAGER` is checked first by the handler, so it wins when both apply.

    `manager_count` is W4's predicate exactly — manager *rows*, with no join to `users`
    (`count_project_managers`) — so a `viewer` holding a stale `kind='manager'` row still
    counts toward the floor. The asymmetry is real and intended: *authority* re-reads the
    live `users.role`, the last-manager floor counts rows. A read that used the stricter
    count would promise a removal the write refuses.
    """
    if kind == "manager" and manager_count <= 1:
        return "LAST_MANAGER"
    return "MEMBER_HAS_TASKS" if assigned_task_count else None


# --------------------------------------------------------------------------- #
# The two values that a verdict cannot express (plan §6.1).
# --------------------------------------------------------------------------- #


def allowed_status_targets(actor: Actor, authority: str, facts: TaskFacts) -> list[str]:
    """The statuses this actor may move this task to **from its current status**.

    A payload field set cannot predict a transition: at `todo`, `{status: "todo"}` is
    refused `INVALID_TRANSITION` and `{status: "in_progress"}` succeeds, with the
    identical field set. So the *values* are published instead of a verdict.

    `[]` for an `in_review` or `accepted` task: neither has an outgoing `PATCH` edge, and
    those transitions belong to submit/accept/reopen, which record who did it.
    """
    if "status" not in authorized_task_fields(actor, authority, facts):
        return []
    return sorted(target for current, target in PATCH_EDGES if current == facts.status)


def editable_fields(actor: Actor, authority: str, facts: TaskFacts) -> list[str]:
    """The fields this actor may edit on **this** task now.

    Authority sets the baseline list; the live state then removes two, because keeping
    them would offer an edit that always fails:

    - **`weight` once the task is `committed`** — a committed task refuses even a valid
      weight with `409 WEIGHT_IMMUTABLE`.
    - **`status` whenever `allowed_status_targets` is empty** — with no reachable target
      every permitted value returns `409 INVALID_TRANSITION`.

    Both facts are columns on the row, so neither costs a query.
    """
    permitted = authorized_task_fields(actor, authority, facts)
    if not permitted:
        return []
    targets = allowed_status_targets(actor, authority, facts)
    return [
        name
        for name in EDITABLE_FIELD_ORDER
        if name in permitted
        and not (name == "weight" and facts.committed)
        and not (name == "status" and not targets)
    ]


# --------------------------------------------------------------------------- #
# The one place the two families are combined — into a *response*, never a decision.
# --------------------------------------------------------------------------- #


def auth_only(allowed: bool) -> ActionState:
    """An authorization-only capability: `eligible` is always `null`, because the outcome
    depends on the request body a read does not have. `null` means "not decidable at read
    time" — it is **not** an absent key, and it still tells a screen whether to render the
    control at all."""
    return ActionState(authorized=allowed, eligible=None, reason=None)


def full(allowed: bool, reason: str | None) -> ActionState:
    """A full capability. **An unauthorized action never carries a reason**, even when a
    specific code exists: "you are not a manager here" and "this is not actionable" must
    not be distinguishable beyond what `my_authority` already says."""
    if not allowed:
        return ActionState(authorized=False, eligible=None, reason=None)
    return ActionState(authorized=True, eligible=reason is None, reason=reason)


def actor_of(user) -> Actor:
    return Actor(user_id=user.id, role=user.role)
