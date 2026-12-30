import React from "react";
import { useTranslation } from "react-i18next";

export function Sparkline({ history, color }: { history: number[]; color: string }) {
  const { t } = useTranslation();
  if (history.length < 2) {
    return (
      <span
        className="min-w-0 overflow-hidden whitespace-nowrap"
        style={{
          fontSize: "9.5px",
          color,
          fontFamily: "var(--font-mono)",
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {(history[history.length - 1] ?? 0).toFixed(1)}
        <span style={{ fontSize: "9px", opacity: 0.7 }}> {t("shellExt.unitMbPerSec")}</span>
      </span>
    );
  }
  // 22% sparkline headroom keeps peak strokes and the live endpoint dot
  // from clipping the top edge of the mini chart.
  const max = Math.max(...history, 0.1) * 1.22;
  const W = 32;
  const H = 16;
  const pts = history
    .map((v, i) => `${(i / (history.length - 1)) * W},${H - (v / max) * (H - 2)}`)
    .join(" ");
  const lastX = W;
  const lastY = H - (history[history.length - 1] / max) * (H - 2);

  return (
    <div className="flex items-center gap-1.5 min-w-0 overflow-hidden">
      <svg width={W} height={H} className="shrink-0" style={{ overflow: "visible" }}>
        <polyline
          points={pts}
          fill="none"
          style={{ stroke: color }}
          strokeWidth="1.5"
          strokeLinejoin="round"
          strokeLinecap="round"
          opacity="0.65"
        />
        <circle cx={lastX} cy={lastY} r="2" opacity="0.9" style={{ fill: color }} />
      </svg>
      <span
        className="truncate"
        style={{
          fontSize: "9.5px",
          color,
          fontFamily: "var(--font-mono)",
          fontVariantNumeric: "tabular-nums",
          minWidth: "30px",
        }}
      >
        {history[history.length - 1].toFixed(1)}
        <span style={{ fontSize: "9px", opacity: 0.7 }}> {t("shellExt.unitMbPerSec")}</span>
      </span>
    </div>
  );
}
