// Codes come from engine/failure_reasons.json; the engine decides them, this only knows which have wording.
const EXPLAINED = [
  "route", "disk", "folder", "ffmpeg", "removed", "login", "busy", "expired", "denied", "content", "unsupported", "network",
] as const;

export type FailureCode = (typeof EXPLAINED)[number];

/** The engine's reason for a failed download, when there is wording for it. */
export function failureCode(rawState?: string, stageDetail?: Record<string, unknown> | null): FailureCode | null {
  const code = stageDetail?.failure_code;
  return rawState === "failed" ? EXPLAINED.find((known) => known === code) ?? null : null;
}
