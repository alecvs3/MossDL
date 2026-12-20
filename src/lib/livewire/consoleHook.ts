/**
 * Dev-only console.error / console.warn ring buffer & throttled telemetry bridge.
 *
 * Captures warnings and errors emitted directly to `console.*` (without going
 * through `emitLog`) into a bounded in-memory ring so Flight Recorder bundles
 * include them, and forwards unique entries at a low rate to `shell.jsonl`.
 */

export interface ConsoleRecord {
  level: "WARN" | "ERROR";
  message: string;
  at: string;
  count: number;
}

const MAX_RING = 80;
const FORWARD_WINDOW_MS = 4000;
const MAX_MESSAGE_LEN = 320;

const SECRET_PARAM_RE =
  /([?&](?:token|auth|key|secret|sig|signature|password|cookie|session|credential|api_key|apikey|bearer|access_token|refresh_token|x-amz-[a-z-]+|expires)=)[^&\s"'<>)]+/gi;
const BEARER_RE = /\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}/gi;
const HEADER_SECRET_RE = /\b((?:authorization|cookie|set-cookie|x-api-key)\s*[:=]\s*)[^\n;,]+/gi;

let installed = false;
let forwarding = false;
const ring: ConsoleRecord[] = [];
const lastForwarded = new Map<string, number>();

export function redactConsoleText(input: string): string {
  return input
    .replace(SECRET_PARAM_RE, "$1[REDACTED]")
    .replace(BEARER_RE, "$1[REDACTED]")
    .replace(HEADER_SECRET_RE, "$1[REDACTED]")
    .slice(0, MAX_MESSAGE_LEN);
}

function formatArg(arg: unknown): string {
  if (typeof arg === "string") return arg;
  if (arg instanceof Error) return `${arg.name}: ${arg.message}`;
  try {
    return JSON.stringify(arg) ?? String(arg);
  } catch {
    return String(arg);
  }
}

export function getRecentConsoleRecords(limit = 10): ConsoleRecord[] {
  return ring.slice(-limit);
}

export function installConsoleHook(
  onForward: (level: "WARN" | "ERROR", message: string) => void,
): void {
  if (installed) return;
  installed = true;

  const wrap = (method: "warn" | "error", level: "WARN" | "ERROR") => {
    const orig = console[method].bind(console);
    console[method] = (...args: unknown[]) => {
      orig(...args);
      if (forwarding) return;
      const joined = args.map(formatArg).join(" ");
      // Avoid recursive loops from telemetry transport or LiveWire itself
      if (joined.includes("[telemetry]") || joined.includes("[LiveWire]")) return;
      const message = redactConsoleText(joined);
      const now = Date.now();
      const prev = ring[ring.length - 1];
      if (prev && prev.level === level && prev.message === message) {
        prev.count += 1;
        prev.at = new Date(now).toISOString();
      } else {
        ring.push({ level, message, at: new Date(now).toISOString(), count: 1 });
        if (ring.length > MAX_RING) ring.shift();
      }
      const key = `${level}|${message.slice(0, 120)}`;
      const prevAt = lastForwarded.get(key) ?? 0;
      if (now - prevAt < FORWARD_WINDOW_MS) return;
      lastForwarded.set(key, now);
      if (lastForwarded.size > 150) {
        for (const [k, ts] of lastForwarded) {
          if (now - ts > FORWARD_WINDOW_MS * 2) lastForwarded.delete(k);
        }
      }
      forwarding = true;
      try {
        onForward(level, message);
      } finally {
        forwarding = false;
      }
    };
  };

  wrap("warn", "WARN");
  wrap("error", "ERROR");
}
