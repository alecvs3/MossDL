import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  buildMonotonePaths,
  computeNiceSpeedScale,
  computeSpeedStats,
  formatChartSpeed,
  type ChartPoint,
} from "../../lib/chartMath";

import type { SpeedBandKind } from "../types";

interface TransferSpeedChartProps {
  /** Transfer speed samples in MB/s (1-second telemetry clock). */
  history: readonly number[];
  /** Optional per-sample Pause/CAPTCHA state bands aligned with `history`. */
  bands?: readonly SpeedBandKind[];
  /** Whether the transfer is actively downloading (enables live pulse beacon). */
  isActive: boolean;
}

const PAD_L = 0;
const PAD_R = 6;
const PAD_T = 10;
const PAD_B = 2;

export function TransferSpeedChart({ history, bands, isActive }: TransferSpeedChartProps) {
  const { t } = useTranslation();
  const gradId = useId();
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ width: 360, height: 112 });
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);

  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;

    const update = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        setSize((prev) =>
          Math.abs(prev.width - rect.width) < 0.5 && Math.abs(prev.height - rect.height) < 0.5
            ? prev
            : { width: rect.width, height: rect.height }
        );
      }
    };

    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Clamp hoverIndex if history shrinks (e.g. switching selected download)
  const activeHoverIndex =
    hoverIndex !== null && hoverIndex >= 0 && hoverIndex < history.length ? hoverIndex : null;

  const stats = useMemo(() => computeSpeedStats(history), [history]);
  const scale = useMemo(() => computeNiceSpeedScale(stats.peak), [stats.peak]);

  const innerW = Math.max(1, size.width - PAD_L - PAD_R);
  const innerH = Math.max(1, size.height - PAD_T - PAD_B);
  const baselineY = PAD_T + innerH;

  const points = useMemo<ChartPoint[]>(() => {
    const n = history.length;
    if (n === 0) return [];
    return history.map((raw, i) => {
      const v = Number.isFinite(raw) && raw > 0 ? raw : 0;
      const clamped = Math.min(v, scale.maxMb);
      const x = PAD_L + (n < 2 ? innerW : (i / (n - 1)) * innerW);
      const y = baselineY - (clamped / scale.maxMb) * innerH;
      return { x, y };
    });
  }, [history, scale.maxMb, innerW, innerH, baselineY]);

  const { linePath, areaPath } = useMemo(
    () => buildMonotonePaths(points, baselineY),
    [points, baselineY]
  );

  // Merge contiguous paused / captcha ticks into translucent vertical chart bands.
  const stateSpans = useMemo(() => {
    if (!bands || bands.length === 0 || points.length < 2) return [];
    const spans: Array<{ kind: "paused" | "captcha"; x1: number; x2: number }> = [];
    const n = Math.min(bands.length, points.length);
    let i = 0;
    while (i < n) {
      const kind = bands[i];
      if (kind !== "paused" && kind !== "captcha") {
        i += 1;
        continue;
      }
      const start = i;
      while (i + 1 < n && bands[i + 1] === kind) i += 1;
      const step = innerW / Math.max(1, points.length - 1);
      const x1 = Math.max(PAD_L, points[start].x - step * 0.45);
      const x2 = Math.min(PAD_L + innerW, points[i].x + step * 0.45);
      spans.push({ kind, x1, x2: Math.max(x1 + 3, x2) });
      i += 1;
    }
    return spans;
  }, [bands, points, innerW]);

  const hoveredBand =
    activeHoverIndex !== null && bands && activeHoverIndex < bands.length
      ? bands[activeHoverIndex]
      : null;

  const avgY =
    stats.average > 0
      ? baselineY - (Math.min(stats.average, scale.maxMb) / scale.maxMb) * innerH
      : null;

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (history.length < 2) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = Math.max(0, Math.min(innerW, e.clientX - rect.left - PAD_L));
    const ratio = relX / innerW;
    const idx = Math.round(ratio * (history.length - 1));
    setHoverIndex(Math.max(0, Math.min(history.length - 1, idx)));
  };

  const handlePointerLeave = () => {
    setHoverIndex(null);
  };

  const inspectedSpeed =
    activeHoverIndex !== null ? Math.max(0, history[activeHoverIndex] || 0) : stats.current;
  const displaySpeed = formatChartSpeed(inspectedSpeed);
  const peakFmt = formatChartSpeed(stats.peak);
  const avgFmt = formatChartSpeed(stats.average);

  const secondsAgo =
    activeHoverIndex !== null ? history.length - 1 - activeHoverIndex : 0;
  const timeLabel =
    secondsAgo === 0 ? t("shellExt.chartNow", "Now") : `-${secondsAgo}s`;

  const hoverPoint = activeHoverIndex !== null ? points[activeHoverIndex] : null;
  const lastPoint = points.length > 0 ? points[points.length - 1] : null;

  // Compute tooltip delta vs average
  let deltaText: string | null = null;
  if (activeHoverIndex !== null && stats.average > 0.01) {
    const pctDiff = Math.round(((inspectedSpeed - stats.average) / stats.average) * 100);
    if (Math.abs(pctDiff) >= 2) {
      deltaText = `${pctDiff > 0 ? "+" : ""}${pctDiff}% ${t("shellExt.chartVsAvg", "vs avg")}`;
    }
  }

  // Flip tooltip left of crosshair when near the right edge
  const flipLeft = hoverPoint !== null && hoverPoint.x > size.width * 0.62;
  const tooltipTop = hoverPoint
    ? Math.max(6, Math.min(size.height - 44, hoverPoint.y - 22))
    : 8;

  return (
    <div
      className="flex-1 flex flex-col min-w-0 select-none"
      style={{ borderLeft: "1px solid var(--line-07)" }}
    >
      {/* Header strip: title + Peak/Avg pills left, live/scrubbed speed right */}
      <div className="flex items-center justify-between gap-2 px-3 pt-2.5 pb-1.5 shrink-0">
        <div className="flex items-center gap-2.5 min-w-0">
          <span
            style={{
              fontSize: "10px",
              fontWeight: 600,
              color: "var(--ink-40)",
              letterSpacing: "0.07em",
              textTransform: "uppercase",
              whiteSpace: "nowrap",
            }}
          >
            {t("shellExt.transferSpeed")}
          </span>
          {stats.peak > 0 && (
            <div
              className="flex items-center gap-2 truncate"
              style={{
                fontSize: "10px",
                color: "var(--ink-40)",
                fontFamily: "'JetBrains Mono',monospace",
                fontVariantNumeric: "tabular-nums",
              }}
            >
              <span>
                {t("shellExt.chartPeak", "Peak")}{" "}
                <span style={{ color: "var(--ink-70)", fontWeight: 500 }}>
                  {peakFmt.value}
                </span>
              </span>
              {stats.average > 0 && (
                <span>
                  {t("shellExt.chartAvg", "Avg")}{" "}
                  <span style={{ color: "var(--ink-70)", fontWeight: 500 }}>
                    {avgFmt.value}
                  </span>
                </span>
              )}
            </div>
          )}
        </div>

        <div
          className="flex items-baseline gap-1.5 shrink-0"
          style={{
            fontFamily: "'JetBrains Mono',monospace",
            fontVariantNumeric: "tabular-nums",
          }}
        >
          {activeHoverIndex !== null && (
            <span
              className="px-1.5 py-0.5 rounded"
              style={{
                fontSize: "9.5px",
                fontWeight: 600,
                color: hoveredBand === "captcha" ? "var(--warning)" : hoveredBand === "paused" ? "var(--ink-70)" : "var(--ink-60)",
                background: hoveredBand === "captcha" ? "rgba(245,158,11,0.16)" : "var(--surface-08)",
              }}
            >
              {timeLabel}
              {hoveredBand === "paused" ? " · Paused" : hoveredBand === "captcha" ? " · CAPTCHA" : ""}
            </span>
          )}
          <span
            style={{
              fontSize: "12px",
              fontWeight: 600,
              color: "var(--accent-light)",
              letterSpacing: "-0.01em",
            }}
          >
            {displaySpeed.value}
          </span>
          <span style={{ fontSize: "10px", color: "var(--ink-40)" }}>
            {displaySpeed.unit}
          </span>
        </div>
      </div>

      {/* Full-bleed edge-to-edge chart stage (zero left gutter) */}
      <div
        ref={stageRef}
        className="relative flex-1 min-h-[96px] w-full overflow-hidden"
        style={{ cursor: history.length >= 2 ? "crosshair" : "default" }}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
      >
        <svg
          width={size.width}
          height={size.height}
          style={{ display: "block", width: "100%", height: "100%" }}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" style={{ stopColor: "var(--accent-light)" }} stopOpacity="0.28" />
              <stop offset="65%" style={{ stopColor: "var(--accent-light)" }} stopOpacity="0.06" />
              <stop offset="100%" style={{ stopColor: "var(--accent-light)" }} stopOpacity="0" />
            </linearGradient>
          </defs>

          {/* Translucent Pause / CAPTCHA state bands behind the speed curve */}
          {stateSpans.map((span, idx) => {
            const isCaptcha = span.kind === "captcha";
            const fill = isCaptcha ? "rgba(245,158,11,0.14)" : "rgba(148,163,184,0.12)";
            const stroke = isCaptcha ? "rgba(245,158,11,0.35)" : "rgba(148,163,184,0.28)";
            const width = span.x2 - span.x1;
            return (
              <g key={`${span.kind}-${idx}`}>
                <rect
                  x={span.x1}
                  y={PAD_T}
                  width={width}
                  height={innerH}
                  fill={fill}
                />
                <line x1={span.x1} y1={PAD_T} x2={span.x1} y2={baselineY} stroke={stroke} strokeWidth="1" strokeDasharray="2 2" />
                {width >= 34 && (
                  <text
                    x={span.x1 + width / 2}
                    y={PAD_T + 11}
                    textAnchor="middle"
                    style={{
                      fontSize: "8px",
                      fontWeight: 700,
                      letterSpacing: "0.06em",
                      fill: isCaptcha ? "var(--warning)" : "var(--ink-45)",
                      fontFamily: "'JetBrains Mono',monospace",
                    }}
                  >
                    {isCaptcha ? "CAPTCHA" : "PAUSED"}
                  </text>
                )}
              </g>
            );
          })}

          {/* Subtle full-bleed horizontal gridlines (top, mid, floor) */}
          {[0, 0.5, 1].map((f) => {
            const y = PAD_T + innerH * (1 - f);
            return (
              <line
                key={f}
                x1={0}
                y1={y}
                x2={size.width}
                y2={y}
                stroke="var(--line-05)"
                strokeWidth="1"
              />
            );
          })}

          {/* Subtle dashed average speed reference line */}
          {avgY !== null && history.length >= 2 && (
            <line
              x1={0}
              y1={avgY}
              x2={size.width}
              y2={avgY}
              stroke="var(--accent-light)"
              strokeOpacity={activeHoverIndex !== null ? 0.35 : 0.18}
              strokeWidth="1"
              strokeDasharray="3 4"
            />
          )}

          {/* Layered gradient area fill */}
          {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}

          {/* Smooth monotone cubic spline */}
          {history.length >= 2 && linePath && (
            <path
              d={linePath}
              fill="none"
              style={{ stroke: "var(--accent-light)" }}
              strokeWidth="1.85"
              strokeLinejoin="round"
              strokeLinecap="round"
            />
          )}

          {/* Interactive hover crosshair & node */}
          {hoverPoint && (
            <g>
              <line
                x1={hoverPoint.x}
                y1={PAD_T}
                x2={hoverPoint.x}
                y2={baselineY}
                stroke="var(--ink-35)"
                strokeWidth="1"
                strokeDasharray="2 2"
              />
              <circle
                cx={hoverPoint.x}
                cy={hoverPoint.y}
                r="7.5"
                style={{ fill: "var(--accent-light)" }}
                opacity="0.2"
              />
              <circle
                cx={hoverPoint.x}
                cy={hoverPoint.y}
                r="3.5"
                style={{ fill: "var(--accent-light)", stroke: "var(--surface-strong)" }}
                strokeWidth="1.5"
              />
            </g>
          )}

          {/* Live endpoint beacon (hidden while scrubbing another point to stay focused) */}
          {lastPoint && activeHoverIndex === null && (
            <g>
              {isActive && (
                <circle
                  cx={lastPoint.x}
                  cy={lastPoint.y}
                  r="3.5"
                  className="dl-chart-pulse"
                  style={{ fill: "var(--accent-light)" }}
                />
              )}
              <circle
                cx={lastPoint.x}
                cy={lastPoint.y}
                r="3.25"
                style={{ fill: "var(--accent-light)", stroke: "var(--surface-strong)" }}
                strokeWidth="1.25"
              />
            </g>
          )}
        </svg>

        {/* Floating inset Y-axis ticks (zero left gutter) */}
        <span
          className="dl-chart-tick"
          style={{ top: `${Math.max(2, PAD_T - 7)}px`, left: "8px" }}
        >
          {scale.topText} {scale.unit}
        </span>
        <span
          className="dl-chart-tick"
          style={{ top: `${PAD_T + innerH / 2 - 7}px`, left: "8px" }}
        >
          {scale.midText}
        </span>

        {/* Subtle right-aligned AVG label on the average reference line */}
        {avgY !== null && history.length >= 2 && (
          <span
            className="dl-chart-tick"
            style={{
              top: `${Math.max(4, Math.min(size.height - 16, avgY - 7))}px`,
              right: "8px",
              color: "var(--accent-light)",
              opacity: activeHoverIndex !== null ? 0.85 : 0.55,
            }}
          >
            {t("shellExt.chartAvgShort", "AVG")}
          </span>
        )}

        {/* Calm empty state when waiting for telemetry samples */}
        {history.length < 2 && (
          <div
            className="absolute inset-0 flex items-center justify-center pointer-events-none"
            style={{ fontSize: "10.5px", color: "var(--ink-40)" }}
          >
            {t("shellExt.chartWaiting", "Waiting for transfer data…")}
          </div>
        )}

        {/* Glassmorphic floating scrub tooltip */}
        {hoverPoint && activeHoverIndex !== null && (
          <div
            className="dl-chart-tooltip pointer-events-none"
            style={{
              top: `${tooltipTop}px`,
              left: flipLeft
                ? `${Math.max(6, hoverPoint.x - 118)}px`
                : `${Math.min(size.width - 116, hoverPoint.x + 10)}px`,
            }}
          >
            <div className="flex items-baseline justify-between gap-2">
              <span
                style={{
                  fontSize: "11px",
                  fontWeight: 700,
                  color: "var(--ink-90)",
                  fontFamily: "'JetBrains Mono',monospace",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {displaySpeed.value}{" "}
                <span style={{ fontSize: "9.5px", fontWeight: 500, color: "var(--ink-50)" }}>
                  {displaySpeed.unit}
                </span>
              </span>
              <span
                style={{
                  fontSize: "9.5px",
                  color: "var(--ink-40)",
                  fontFamily: "'JetBrains Mono',monospace",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {timeLabel}
              </span>
            </div>
            {deltaText && (
              <div
                style={{
                  fontSize: "9.5px",
                  color: inspectedSpeed >= stats.average ? "var(--accent-light)" : "var(--ink-50)",
                  fontFamily: "'JetBrains Mono',monospace",
                  marginTop: "1px",
                }}
              >
                {deltaText}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
