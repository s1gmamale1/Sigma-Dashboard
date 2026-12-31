/**
 * The members panel — `GET`, `PATCH` and `DELETE /projects/{id}/members`.
 *
 * Both writes are guarded on the **member row's** own version, which is the row
 * those routes lock; the project version would be the wrong validator and the
 * server would answer 412. Every control reads its own `ActionState` from the
 * row: LAST_MANAGER and MEMBER_HAS_TASKS are refusals a person can act on, so
 * they show disabled with the server's reason rather than disappearing.
 *
 * The picker below takes no member list to subtract: the candidate read it uses
 * already excludes everyone holding a membership row.
 */
import { useProjectMembers } from "../../../lib/deliveryApi";
import { deliveryApi, guardKeys, projectReadKeys, useDeliveryWrite } from "../../../lib/deliveryApi";
import type { ActionState, DeletedOut, MemberList, MemberOut } from "../../../lib/deliveryApi";
import { ActionButton, rowLabel, useMobileReadOnly } from "../shared";
import { AddMemberForm } from "./AddMemberForm";
import { Panel, ScreenState, WriteNoticeList } from "./parts";

type Member = MemberList["items"][number];

export interface MembersPanelProps {
  projectId: number;
  /** `member.add` from the project record. */
  addAction: ActionState | undefined;
  /**
   * How a notice names this project after the screen has left it.
   *
   * Optional, and neutral when absent, for the same reason the shell's
   * breadcrumb trail is: an id is not a label, but `Project 12` is at least
   * true, and the identity this panel's writes turn on is the id either way.
   */
  projectName?: string;
}

export function MembersPanel({ projectId, addAction, projectName }: MembersPanelProps) {
  const members = useProjectMembers(projectId);
  const readOnly = useMobileReadOnly();

  /**
   * The record these writes are about: the project whose members these are.
   *
   * One mounted panel serves every project — the overview renders it unkeyed,
   * and a walk to an already-cached sibling re-renders rather than remounts it —
   * so this is what closes the generation the previous project's notice and
   * retry belonged to. The member rows live inside it, which is why the project
   * is the identity and the member row is only the guard.
   *
   * The *name* each write reports under is the row's, though — see `rowLabel`
   * below. "That change could not be saved · Academy Platform" is true of a
   * removed member and says nothing about which one.
   */
  const identity = { key: guardKeys.project(projectId), label: projectName ?? `Project ${projectId}` };

  /**
   * The member row as the **latest** read holds it — looked up by id, never
   * taken from the intent.
   *
   * The intent keeps the row the person pressed on, because its `version` is
   * what the `Idempotency-Key` was minted against. Its `allowed_actions` are a
   * snapshot though, and the refetch every write performs is exactly where a
   * demotion or a LAST_MANAGER refusal arrives — so the authority is read from
   * here and the request body from there. A row that has left the list answers
   * `undefined`, which fails closed.
   */
  const liveActions = (memberId: number) =>
    members.data?.items.find((item) => item.id === memberId)?.allowed_actions;

  const patch = useDeliveryWrite<{ member: Member; kind: "manager" | "member" }, MemberOut>({
    run: ({ member, kind }, ctx) =>
      deliveryApi.patchMember(projectId, member.id, { kind }, {
        ifMatch: member.version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /* The project is the key — a role change is submitted straight from its row,
       and nothing on this panel selects that row — but the *name* is resolved as
       the request goes out, so a failure reported after the person has left the
       project says which member it was about rather than only which project. */
    identity: { key: identity.key, label: ({ member }) => rowLabel(identity.label, member.display_name) },
    authority: ({ member }) => liveActions(member.id)?.["member.update"],
    guards: ({ member }) => guardKeys.member(projectId, member.id),
    blocked: readOnly,
  });

  const remove = useDeliveryWrite<Member, DeletedOut>({
    run: (member, ctx) =>
      deliveryApi.deleteMember(projectId, member.id, {
        ifMatch: member.version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /* Named by the member it removes, for the same reason the patch is. */
    identity: { key: identity.key, label: (member) => rowLabel(identity.label, member.display_name) },
    authority: (member) => liveActions(member.id)?.["member.delete"],
    guards: (member) => guardKeys.member(projectId, member.id),
    blocked: readOnly,
  });

  /**
   * Every outcome this panel is still waiting on, one per member and operation.
   *
   * One notice about one write cannot serve a table: both hooks hold a single
   * `error`, and both are above every row, so whichever press was made second
   * took the first's only voice. Fail a role change for member 31, then fail a
   * removal of member 32, and the notice showed 31's sentence — `patch` came
   * first in the `??` expression — under a Try again that patched 31 again. Fail
   * 31's change, start its retry and remove 32 successfully, and when 31's retry
   * failed there was nothing on screen at all: 32 was the newest press and 32
   * had nothing to report. See `OutstandingWrite`.
   */
  const outcomes = [...patch.outstanding, ...remove.outstanding].sort((a, b) => a.at - b.at);

  return (
    <Panel title="Members">
      <ScreenState
        state={members}
        empty="No members on this project."
        ready={(list: MemberList) => (
          <table className="delivery-table">
            <caption>Project members</caption>
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col">Username</th>
                <th scope="col">Account role</th>
                <th scope="col">Project role</th>
                {readOnly ? null : <th scope="col">Actions</th>}
              </tr>
            </thead>
            <tbody>
              {list.items.map((member) => (
                <tr key={member.id}>
                  <th scope="row">{member.display_name}</th>
                  <td>{member.username}</td>
                  <td>{member.account_role}</td>
                  <td>{member.kind === "manager" ? "Manager" : "Member"}</td>
                  {readOnly ? null : (
                    <td className="delivery-table__actions">
                      <ActionButton
                        action={member.allowed_actions?.["member.update"]}
                        pending={patch.pending}
                        className="action action--quiet"
                        onClick={() =>
                          void patch.submit({ member, kind: member.kind === "manager" ? "member" : "manager" })
                        }
                      >
                        {member.kind === "manager" ? "Make member" : "Make manager"}
                      </ActionButton>
                      <ActionButton
                        action={member.allowed_actions?.["member.delete"]}
                        pending={remove.pending}
                        className="action action--quiet"
                        onClick={() => void remove.submit(member)}
                      >
                        Remove
                      </ActionButton>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      />
      {/* A retry is a write: the compact shell takes its control with every
          other one, and so does a refetch that withdraws the action behind the
          row it would re-send — `canRetry` is that same authority, per entry and
          re-read on every render. The message it explains stays either way.

          One entry per member and operation, each naming its own row, so a
          failure is never replaced by a press on another member — see
          `WriteNoticeList`. */}
      <WriteNoticeList outcomes={outcomes} pending={patch.pending || remove.pending} readOnly={readOnly} />
      {/* Mounted at every width, and it decides for itself whether to draw a
          picker. Gating it on `readOnly` here is what made a rotation past 860px
          erase an add nobody had an answer to: the outcome is that form's own
          hook state, the request had already settled, so there was no in-flight
          answer left for the shell's `OutlivedWriteNotices` to carry either —
          which is the same silence G4 was un-waived to end. Down here the form
          renders its report and no control. */}
      <AddMemberForm projectId={projectId} action={addAction} projectName={projectName} />
    </Panel>
  );
}
