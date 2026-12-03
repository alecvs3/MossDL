import { pauseTask, restartTask, resumeTask, startTask, type Task, type TaskAction } from "../api";

export async function performTaskAction(task: Task, action: TaskAction): Promise<Task> {
  switch (action) {
    case "pause":
      return pauseTask(task);
    case "resume":
      if (task.state === "canceled" || task.state === "failed") {
        return restartTask(task);
      }
      if (task.state === "queued") {
        return startTask(task);
      }
      return resumeTask(task);
    case "stop":
      // Stop is concrete: pause the transfer cleanly without discarding progress.
      return pauseTask(task);
    case "restart":
      return restartTask(task);
  }
}
