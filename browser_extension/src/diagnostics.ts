/**
 * Privacy-safe structured local diagnostics for MossDL Capture.
 * Deliberately excludes URLs, cookies, tokens, headers, and payloads.
 */

export interface DiagnosticEntry {
  ts: string;
  event: string;
  reason: string;
  count: number;
}

export interface DiagnosticsSnapshot {
  total_events: number;
  counters: Record<string, number>;
  recent: DiagnosticEntry[];
}

const MAX_RECENT = 80;
const recent: DiagnosticEntry[] = [];
const counters = new Map<string, number>();

export function report(event: string, reason: string): void {
  const safeEvent = String(event || "unknown").slice(0, 64);
  const safeReason = String(reason || "unspecified").slice(0, 64);
  const key = `${safeEvent}:${safeReason}`;
  counters.set(key, (counters.get(key) ?? 0) + 1);
  const ts = new Date().toISOString();
  const prev = recent[recent.length - 1];
  if (prev && prev.event === safeEvent && prev.reason === safeReason) {
    prev.count += 1;
    prev.ts = ts;
  } else {
    recent.push({ ts, event: safeEvent, reason: safeReason, count: 1 });
    if (recent.length > MAX_RECENT) recent.shift();
  }
  console.warn(JSON.stringify({ component: "mossdl-capture", event: safeEvent, reason: safeReason }));
}

export function getDiagnosticsSnapshot(): DiagnosticsSnapshot {
  let total = 0;
  const counterObj: Record<string, number> = {};
  for (const [k, v] of counters) {
    counterObj[k] = v;
    total += v;
  }
  return { total_events: total, counters: counterObj, recent: recent.slice() };
}

export function clearDiagnostics(): void {
  counters.clear();
  recent.length = 0;
}
