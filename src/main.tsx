import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./i18n";
import App from "./App";
import "./figma/index.css";
import "./figma/ui/controls.css";
import { emitLog } from "./lib/telemetry";
import { initLiveWireTracker, noteLiveWireError } from "./lib/livewire/tracker";
import { DevHud } from "./lib/livewire/DevHud";

if (typeof navigator !== "undefined" && /\blinux\b/i.test(navigator.userAgent || navigator.platform || "")) {
  document.documentElement.classList.add("platform-linux");
}

if (import.meta.env.DEV) {
  initLiveWireTracker();
}

// ─── Global Verbose Error Interceptors ───────────────────────────────────────
const diagBanner = [
  "============================================================",
  " MossDL Dev Console initialized - Verbose diagnostics active",
  "============================================================",
].join("\n");
console.log(`%c${diagBanner}`, "color: #60a5fa;");

// ─── Suppress Unhandled Default Browser Shortcuts ────────────────────────────
// Run in bubble phase so app hotkeys (Ctrl+F, custom bindings) run first,
// while unhandled webview defaults (Print, Save As, View Source, Find, Caret Browsing) stay suppressed.
window.addEventListener("keydown", (e: KeyboardEvent) => {
  if (e.defaultPrevented) return;
  const ctrlOrMeta = e.ctrlKey || e.metaKey;
  if (ctrlOrMeta) {
    const k = e.key.toLowerCase();
    if (["p", "s", "u", "d", "f", "g", "h", "j"].includes(k)) {
      e.preventDefault();
      return;
    }
    if (!import.meta.env.DEV && (k === "r" || e.key === "F5")) {
      e.preventDefault();
      return;
    }
  }
  if (e.key === "F3" || e.key === "F7") {
    e.preventDefault();
    return;
  }
  if (!import.meta.env.DEV && e.key === "F5") {
    e.preventDefault();
  }
});

function safeStringify(value: unknown): string {
  try {
    return JSON.stringify(value) ?? String(value);
  } catch {
    return String(value);
  }
}

window.addEventListener("error", (event) => {
  const { error, message, filename, lineno, colno } = event;
  console.error(
    `%c🔥 [UNCAUGHT ERROR] ${message}`,
    "color: #ef4444; font-weight: bold; font-size: 13px;",
  );
  console.error("  File:    ", filename ?? "(unknown)");
  console.error("  Line:Col:", `${lineno}:${colno}`);
  console.error("  Time:    ", new Date().toISOString());
  if (error?.stack) {
    console.error("  Stack:\n", error.stack);
  }
  if (error && typeof error === "object") {
    try {
      const keys = Object.keys(error).filter((k) => k !== "stack" && k !== "message");
      if (keys.length > 0) {
        console.error("  Extra Props:", Object.fromEntries(keys.map((k) => [k, (error as Record<string, unknown>)[k]])));
      }
    } catch { /* ignore */ }
  }
  emitLog("ERROR", "ui:error", String(message || "Uncaught browser exception"), {
    filename,
    lineno,
    colno,
  }, error);
  if (import.meta.env.DEV) {
    noteLiveWireError(String(message || "Uncaught browser exception"));
  }
});

window.addEventListener("unhandledrejection", (event) => {
  const reason = event.reason;
  const reasonStr = reason instanceof Error
    ? reason.message
    : typeof reason === "string"
      ? reason
      : safeStringify(reason);
  console.error(
    `%c🔥 [UNHANDLED PROMISE REJECTION] ${reasonStr}`,
    "color: #f97316; font-weight: bold; font-size: 13px;",
  );
  console.error("  Time:    ", new Date().toISOString());
  if (reason instanceof Error && reason.stack) {
    console.error("  Stack:\n", reason.stack);
  }
  if (reason && typeof reason === "object" && !(reason instanceof Error)) {
    try {
      console.error("  Full Reason:", JSON.stringify(reason, null, 2));
    } catch { /* ignore non-serializable */ }
  }
  emitLog("ERROR", "ui:unhandled_rejection", `Unhandled Promise Rejection: ${reasonStr}`, {
    reason: typeof reason === "object" ? safeStringify(reason) : String(reason),
  }, reason);
  if (import.meta.env.DEV) {
    noteLiveWireError(`Unhandled rejection: ${reasonStr}`);
  }
});

import { TelemetryErrorBoundary } from "./components/TelemetryErrorBoundary";

// ─── React Mount ─────────────────────────────────────────────────────────────
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <TelemetryErrorBoundary>
      <App />
    </TelemetryErrorBoundary>
    {import.meta.env.DEV ? <DevHud /> : null}
  </StrictMode>,
);

