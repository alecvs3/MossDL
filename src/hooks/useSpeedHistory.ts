import { useMemo, useRef } from "react";
import type { Task } from "../api";

const MAX_SAMPLES = 48;
const SAMPLING_STATES = new Set(["resolving", "preflight", "downloading", "retrying"]);

export function useSpeedHistory(tasks: Task[]): Record<string, number[]> {
  const historyRef = useRef<Record<string, number[]>>({});

  return useMemo(() => {
    const current = historyRef.current;
    let changed = false;
    let next: Record<string, number[]> | null = null;

    for (const task of tasks) {
      const speed = Math.max(0, task.speed_bytes_per_second || 0);
      const samples = current[task.id];
      const isSampling = SAMPLING_STATES.has(task.state);
      // The snapshot is the engine telemetry clock. Record every observation
      // synchronously with the tasks update so we never trigger a second
      // post-commit React render cascade. Keep terminal/paused histories intact
      // without allocating new arrays on every tick.
      const shouldSample = isSampling
        ? (speed > 0 || !samples || samples.length === 0 || samples[samples.length - 1] !== speed)
        : (!samples || samples.length === 0);
      if (shouldSample) {
        if (!next) next = { ...current };
        const prev = samples || [];
        next[task.id] = [...prev, speed].slice(-MAX_SAMPLES);
        changed = true;
      }
    }

    const activeIds = new Set(tasks.map((task) => task.id));
    for (const id of Object.keys(current)) {
      if (!activeIds.has(id)) {
        if (!next) next = { ...current };
        delete next[id];
        changed = true;
      }
    }

    if (!changed || !next) return current;
    historyRef.current = next;
    return next;
  }, [tasks]);
}
