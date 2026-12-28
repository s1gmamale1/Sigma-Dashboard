/**
 * The work module: the board and the task record.
 *
 * The board renders inside the workspace shell (`/projects/:projectId/work`),
 * so it takes `projectId` as a prop from the shell's outlet rather than reading
 * the router param again. The task record is its own route under the same shell
 * and takes both ids.
 *
 * Board rules fixed here for the later stage: four columns in
 * `TASK_STATUSES` order from `order=board`, the add control on Todo only, and no
 * text search — the API has no task search and a client-side one would filter
 * the page rather than the project.
 */
import { useParams } from "react-router-dom";

import NotFoundPage from "../../../routes/NotFoundPage";
import { TASK_STATUSES, parseRecordId, useProjectTasks, useTask } from "../../../lib/deliveryApi";
import { ScreenState, useWorkspaceContext } from "../project";
import { useMobileReadOnly } from "../shared";
import "./work.css";

export interface WorkBoardProps {
  projectId: number;
}

export interface TaskRecordProps {
  projectId: number;
  taskId: number;
}

export function WorkBoard({ projectId }: WorkBoardProps) {
  const tasks = useProjectTasks(projectId, { order: "board", limit: 100 });
  const readOnly = useMobileReadOnly();
  return (
    <section className="delivery-board" aria-label="Work board" data-read-only={readOnly ? "true" : undefined}>
      <ScreenState state={tasks} empty="No tasks on this project." ready={() => (
        <div className="delivery-board__columns">
          {/* Stage 3 fills each column from `tasks.data.items`. The columns and
              their order are fixed here so the board and the task record agree. */}
          {TASK_STATUSES.map((status) => (
            <div key={status} className="delivery-board__column" data-status={status} />
          ))}
        </div>
      )} />
    </section>
  );
}

export function TaskRecord({ projectId, taskId }: TaskRecordProps) {
  const task = useTask(projectId, taskId);
  if (task.denied) return <NotFoundPage />;
  return (
    <article className="delivery-task" aria-label="Task record">
      <ScreenState state={task} empty="This task is not available." ready={() => null} />
    </article>
  );
}

/* -------------------------------------------------------------------------- */
/* Route adapters                                                              */
/* -------------------------------------------------------------------------- */

export function WorkBoardRoute() {
  return <WorkBoard projectId={useWorkspaceContext().projectId} />;
}

export function TaskRecordRoute() {
  const { projectId } = useWorkspaceContext();
  const taskId = parseRecordId(useParams().taskId);
  // An unusable task id asks nothing: the server's answer would be the same
  // generic 404, and sending it would only confirm the project exists.
  if (taskId === null) return <NotFoundPage />;
  return <TaskRecord projectId={projectId} taskId={taskId} />;
}
