// One line of the log panel. Memoised: the panel gets new lines every second and must not draw the old ones again.
import React from "react";
import { useTranslation } from "react-i18next";
import type { LogEvent } from "../api";

const LEVEL_COLORS: Record<string, { bg: string; text: string; border: string }> = {
  CRITICAL: { bg: "rgba(239, 68, 68, 0.25)", text: "#fca5a5", border: "rgba(239, 68, 68, 0.5)" },
  ERROR: { bg: "rgba(239, 68, 68, 0.2)", text: "var(--danger)", border: "rgba(239, 68, 68, 0.4)" },
  WARNING: { bg: "rgba(245, 158, 11, 0.2)", text: "#fbbf24", border: "rgba(245, 158, 11, 0.4)" },
  WARN: { bg: "rgba(245, 158, 11, 0.2)", text: "#fbbf24", border: "rgba(245, 158, 11, 0.4)" },
  INFO: { bg: "rgba(59, 130, 246, 0.2)", text: "#60a5fa", border: "rgba(59, 130, 246, 0.4)" },
  DEBUG: { bg: "rgba(148, 163, 184, 0.15)", text: "#94a3b8", border: "rgba(148, 163, 184, 0.3)" },
};

export function formatTimestamp(isoStr: string): string {
  try {
    const d = new Date(isoStr);
    const h = String(d.getHours()).padStart(2, "0");
    const m = String(d.getMinutes()).padStart(2, "0");
    const s = String(d.getSeconds()).padStart(2, "0");
    const ms = String(d.getMilliseconds()).padStart(3, "0");
    return `${h}:${m}:${s}.${ms}`;
  } catch {
    return isoStr;
  }
}

export const DevLogRow = React.memo(function DevLogRow({ ev, rowKey, isExpanded, onToggle, copyText }: {
  ev: LogEvent;
  rowKey: string;
  isExpanded: boolean;
  onToggle: (rowKey: string) => void;
  copyText: (text: string, label: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const lvl = ev.level.toUpperCase();
  const colors = LEVEL_COLORS[lvl] || LEVEL_COLORS.INFO;

  return (
    <div
      style={{
        // Rows outside the view cost no layout or paint. The size is a closed row's exact height, so the panel can scroll to the end.
        contentVisibility: "auto",
        containIntrinsicSize: "auto 26px",
        borderBottom: "1px solid var(--line-05)",
        backgroundColor: isExpanded ? "rgba(255,255,255,0.04)" : "transparent",
      }}
    >
      {/* Row Header */}
      <div
        onClick={() => onToggle(rowKey)}
        style={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          height: "26px",
          padding: "4px 12px",
          cursor: "pointer",
          userSelect: "none",
          transition: "background-color 0.1s",
        }}
        onMouseEnter={(e) => {
          if (!isExpanded) e.currentTarget.style.backgroundColor = "rgba(255,255,255,0.02)";
        }}
        onMouseLeave={(e) => {
          if (!isExpanded) e.currentTarget.style.backgroundColor = "transparent";
        }}
      >
        <span style={{ color: "#475569", fontSize: "10px", width: "12px" }}>
          {isExpanded ? "▼" : "▶"}
        </span>
        <span style={{ color: "#64748b", fontSize: "11px", whiteSpace: "nowrap" }}>
          {formatTimestamp(ev.timestamp)}
        </span>
        <span
          style={{
            padding: "1px 6px",
            borderRadius: "3px",
            fontSize: "10px",
            fontWeight: 700,
            backgroundColor: colors.bg,
            color: colors.text,
            border: `1px solid ${colors.border}`,
            whiteSpace: "nowrap",
          }}
        >
          {lvl}
        </span>
        <span
          style={{
            color: "#94a3b8",
            fontSize: "10px",
            whiteSpace: "nowrap",
          }}
        >
          {ev.tier}
        </span>
        <span
          style={{
            color: "#38bdf8",
            fontSize: "11px",
            fontWeight: 600,
            whiteSpace: "nowrap",
          }}
        >
          [{ev.subsystem}]
        </span>
        <span
          style={{
            flex: 1,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
            color: colors.text === "var(--danger)" ? "#fca5a5" : "#e2e8f0",
          }}
        >
          {ev.message}
        </span>
        {ev.duration_ms != null && (
          <span
            style={{
              fontSize: "10px",
              color: "#94a3b8",
              backgroundColor: "var(--surface-05)",
              padding: "1px 5px",
              borderRadius: "3px",
              whiteSpace: "nowrap",
            }}
          >
            {t("exploreExt.devLogDurationMs", { ms: ev.duration_ms })}
          </span>
        )}
      </div>

      {/* Expanded Details Accordion */}
      {isExpanded && (
        <div
          style={{
            padding: "8px 16px 12px 36px",
            backgroundColor: "rgba(0,0,0,0.25)",
            borderTop: "1px solid var(--line-05)",
            display: "flex",
            flexDirection: "column",
            gap: "8px",
          }}
        >
          {/* Error & Traceback Box */}
          {ev.error && (
            <div
              style={{
                backgroundColor: "#180e12",
                border: "1px solid rgba(239, 68, 68, 0.3)",
                borderRadius: "4px",
                padding: "8px 12px",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: "4px",
                }}
              >
                <span style={{ color: "#ef4444", fontWeight: 700, fontSize: "11px" }}>
                  {ev.error.type}: {ev.error.message}
                </span>
                {ev.error.traceback && (
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      void copyText(ev.error!.traceback!, t("exploreExt.devLogTracebackLabel"));
                    }}
                    style={{
                      background: "none",
                      border: "1px solid rgba(239, 68, 68, 0.4)",
                      color: "#fca5a5",
                      borderRadius: "3px",
                      fontSize: "10px",
                      padding: "2px 6px",
                      cursor: "pointer",
                    }}
                  >
                    {t("exploreExt.devLogCopyTraceback")}
                  </button>
                )}
              </div>
              {ev.error.traceback && (
                <pre
                  style={{
                    margin: 0,
                    color: "var(--danger)",
                    fontSize: "11px",
                    lineHeight: 1.4,
                    overflowX: "auto",
                    whiteSpace: "pre-wrap",
                  }}
                >
                  {ev.error.traceback}
                </pre>
              )}
            </div>
          )}

          {/* Structured Context JSON */}
          {ev.context && Object.keys(ev.context).length > 0 && (
            <div
              style={{
                backgroundColor: "#0d1527",
                border: "1px solid rgba(59, 130, 246, 0.25)",
                borderRadius: "4px",
                padding: "8px 12px",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: "4px",
                }}
              >
                <span style={{ color: "#60a5fa", fontWeight: 600, fontSize: "11px" }}>
                  {t("exploreExt.devLogContextMetadata")}
                </span>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    void copyText(JSON.stringify(ev.context, null, 2), t("exploreExt.devLogContextJsonLabel"));
                  }}
                  style={{
                    background: "none",
                    border: "1px solid rgba(59, 130, 246, 0.4)",
                    color: "#93c5fd",
                    borderRadius: "3px",
                    fontSize: "10px",
                    padding: "2px 6px",
                    cursor: "pointer",
                  }}
                >
                  {t("exploreExt.devLogCopyJson")}
                </button>
              </div>
              <pre
                style={{
                  margin: 0,
                  color: "#93c5fd",
                  fontSize: "11px",
                  lineHeight: 1.4,
                  overflowX: "auto",
                }}
              >
                {JSON.stringify(ev.context, null, 2)}
              </pre>
            </div>
          )}

          {/* Raw Event Copier */}
          <div style={{ display: "flex", gap: "8px", marginTop: "2px" }}>
            <button
              onClick={(e) => {
                e.stopPropagation();
                void copyText(JSON.stringify(ev, null, 2), t("exploreExt.devLogRawEventLabel"));
              }}
              style={{
                background: "none",
                border: "1px solid var(--line-10)",
                color: "#94a3b8",
                borderRadius: "3px",
                fontSize: "10px",
                padding: "2px 6px",
                cursor: "pointer",
              }}
            >
              {t("exploreExt.devLogCopyRawEventJson")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
});
