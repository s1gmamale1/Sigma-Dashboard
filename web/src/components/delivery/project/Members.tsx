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
import { ActionButton, useMobileReadOnly } from "../shared";
import { AddMemberForm } from "./AddMemberForm";
import { Panel, ScreenState, WriteNotice } from "./parts";

type Member = MemberList["items"][number];

export interface MembersPanelProps {
  projectId: number;
  /** `member.add` from the project record. */
  addAction: ActionState | undefined;
}

export function MembersPanel({ projectId, addAction }: MembersPanelProps) {
  const members = useProjectMembers(projectId);
  const readOnly = useMobileReadOnly();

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
    authority: (member) => liveActions(member.id)?.["member.delete"],
    guards: (member) => guardKeys.member(projectId, member.id),
    blocked: readOnly,
  });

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
                        onClick={() => void patch.submit({ member, kind: member.kind === "manager" ? "member" : "manager" })}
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
          intent being held — `canRetry` is that same authority, re-read on
          every render. The message it explains stays either way.

          Which write to re-send is decided by which one is *carrying* the
          error, which is the thing a retry clears — so the notice holds the
          pair it started with rather than re-reading this expression mid-flight.
          Both branches are gated, not just the first. */}
      <WriteNotice
        error={patch.error ?? remove.error}
        onRetry={
          patch.error
            ? patch.canRetry ? patch.retry : undefined
            : remove.canRetry ? remove.retry : undefined
        }
        pending={patch.pending || remove.pending}
        readOnly={readOnly}
      />
      {readOnly ? null : (
        <AddMemberForm projectId={projectId} action={addAction} />
      )}
    </Panel>
  );
}
