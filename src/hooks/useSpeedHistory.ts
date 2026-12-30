import { useMemo, useRef } from "react";
import type { Task } from "../api";
import type { SpeedBandKind } from "../figma/types";

const MAX_SAMPLES = 48;
const SAMPLING_STATES = new Set(["resolving", "preflight", "downloading", "retrying"]);
const CAPTCHA_STAGES = new Set(["captcha_challenge_detected", "captcha_solving", "captcha_verifying"]);

function classifyBand(task: Task): SpeedBandKind {
  if (task.state === "needs_user" || (task.stage && CAPTCHA_STAGES.has(task.stage))) {
    return "captcha";
  }
  if (task.state === "paused") {
    return "paused";
  }
  return "active";
}

export function useSpeedHistory(tasks: Task[]): Record<string, number[]> {
  const historyRef = useRef<Record<string, number[]>>({});

  return useMemo(() => {
    const current = historyRef.current;
    let changed = false;
    let next: Record<string, number[]> | null = null;

    for (const task of tasks) {
      const band = classifyBand(task);
      const speed = band === "active" ? Math.max(0, task.speed_bytes_per_second || 0) : 0;
      const samples = current[task.id];
      const isSampling = SAMPLING_STATES.has(task.state) || band === "paused" || band === "captcha";
      // The snapshot is the engine telemetry clock. Record every observation
      // synchronously with the tasks update so we never trigger a second
      // post-commit React render cascade. Keep terminal histories intact
      // without allocating new arrays on every tick.
      const shouldSample = isSampling
        ? (speed > 0 || band !== "active" || !samples || samples.length === 0 || samples[samples.length - 1] !== speed)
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

/** Tracks per-sample Pause/CAPTCHA state bands aligned with `useSpeedHistory`. */
export function useSpeedBands(tasks: Task[]): Record<string, SpeedBandKind[]> {
  const bandsRef = useRef<Record<string, SpeedBandKind[]>>({});

  return useMemo(() => {
    const current = bandsRef.current;
    let changed = false;
    let next: Record<string, SpeedBandKind[]> | null = null;

    for (const task of tasks) {
      const band = classifyBand(task);
      const speed = band === "active" ? Math.max(0, task.speed_bytes_per_second || 0) : 0;
      const samples = current[task.id];
      const isSampling = SAMPLING_STATES.has(task.state) || band === "paused" || band === "captcha";
      const shouldSample = isSampling
        ? (speed > 0 || band !== "active" || !samples || samples.length === 0 || samples[samples.length - 1] !== band)
        : (!samples || samples.length === 0);
      if (shouldSample) {
        if (!next) next = { ...current };
        const prev = samples || [];
        next[task.id] = [...prev, band].slice(-MAX_SAMPLES);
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
    bandsRef.current = next;
    return next;
  }, [tasks]);
}
