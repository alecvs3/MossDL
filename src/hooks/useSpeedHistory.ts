import { useMemo, useRef } from "react";
import type { Task } from "../api";

const MAX_SAMPLES = 48;
const SAMPLING_STATES = new Set(["resolving", "preflight", "downloading", "retrying", "paused", "queued"]);

export function useSpeedHistory(tasks: Task[]): Record<string, number[]> {
  const historyRef = useRef<Record<string, number[]>>({});

  return useMemo(() => {
    const current = historyRef.current;
    let changed = false;
    const next: Record<string, number[]> = { ...current };

    for (const task of tasks) {
      const speed = Math.max(0, task.speed_bytes_per_second || 0);
      const samples = next[task.id] || [];
      // The snapshot is the engine telemetry clock. Record every observation
      // synchronously with the tasks update so we never trigger a second
      // post-commit React render cascade. Keep terminal histories intact when
      // the engine leaves the task in the list.
      if (SAMPLING_STATES.has(task.state) || samples.length === 0) {
        next[task.id] = [...samples, speed].slice(-MAX_SAMPLES);
        changed = true;
      }
    }

    const activeIds = new Set(tasks.map((task) => task.id));
    for (const id of Object.keys(next)) {
      if (!activeIds.has(id)) {
        delete next[id];
        changed = true;
      }
    }

    if (!changed) return current;
    historyRef.current = next;
    return next;
  }, [tasks]);
}
