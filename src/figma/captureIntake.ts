import type { CaptureBatch } from "../api";

export type CapturedIntake = { url: string; batchId: string };

/**
 * What closing the window of a captured link removes: `hide` from this window's lists, `dismiss` in the engine.
 * A capture that was used keeps the state the engine gave it ("imported" or "duplicate"), and one with
 * more links than the window showed stays when the window is cancelled.
 */
export function closeCapture(batches: CaptureBatch[], target: CapturedIntake, used: boolean): { hide: string[]; dismiss: string[] } {
  const own = batches.find((b) => b.batch_id === target.batchId);
  const copies = batches
    .filter((b) => b.batch_id !== target.batchId && b.state === "pending" && b.candidates?.length === 1 && b.candidates[0]?.url === target.url)
    .map((b) => b.batch_id);
  if (used) return { hide: [target.batchId, ...copies], dismiss: copies };
  const cancelled = own?.state === "pending" && (own.candidates?.length ?? 0) <= 1 ? [target.batchId, ...copies] : copies;
  return { hide: cancelled, dismiss: cancelled };
}
