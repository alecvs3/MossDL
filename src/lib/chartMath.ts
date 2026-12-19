/**
 * Pure math utilities for TransferSpeedChart:
 * - Human-friendly "nice ceiling" Y-axis scaling (auto-adapting KB/s ↔ MB/s)
 * - Fritsch–Carlson monotone cubic spline SVG path builder (zero overshoot)
 * - Transfer speed summary statistics
 */

export interface ChartPoint {
  x: number;
  y: number;
}

export interface SpeedScale {
  /** Ceiling value in MB/s used for Y coordinate mapping. */
  maxMb: number;
  /** Midpoint value in MB/s (maxMb / 2). */
  midMb: number;
  /** Display unit for the active scale. */
  unit: "KB/s" | "MB/s";
  /** Clean formatted top tick number (e.g. "30" or "500"). */
  topText: string;
  /** Clean formatted mid tick number (e.g. "15" or "250"). */
  midText: string;
}

export interface SpeedStats {
  current: number;
  peak: number;
  peakIndex: number;
  average: number;
}

const NICE_MB_STEPS = [
  1, 2, 5, 10, 15, 20, 25, 30, 40, 50, 60, 75, 100, 125, 150, 200, 250, 300,
  400, 500, 750, 1000, 1500, 2000, 5000, 10000,
];

const NICE_KB_STEPS = [10, 20, 50, 100, 200, 250, 500, 750, 1000];

const HEADROOM = 1.18;

function formatTickValue(v: number): string {
  if (Number.isInteger(v)) return String(v);
  const rounded = Math.round(v * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

/**
 * Compute a clean, human-friendly Y-axis ceiling for speed samples (in MB/s).
 * Automatically drops to KB/s when peak speed is below ~0.85 MB/s so slower
 * transfers remain legible instead of hugging the floor.
 */
export function computeNiceSpeedScale(peakMb: number): SpeedScale {
  const safePeak = Number.isFinite(peakMb) && peakMb > 0 ? peakMb : 0;

  // Idle / all-zero state: show a calm 10 MB/s ceiling
  if (safePeak === 0) {
    return {
      maxMb: 10,
      midMb: 5,
      unit: "MB/s",
      topText: "10",
      midText: "5",
    };
  }

  const targetMb = safePeak * HEADROOM;

  // Sub-1 MB/s range → use KB/s steps
  if (targetMb < 1) {
    const targetKb = targetMb * 1024;
    const stepKb =
      NICE_KB_STEPS.find((s) => s >= targetKb) ??
      NICE_KB_STEPS[NICE_KB_STEPS.length - 1];
    const maxMb = stepKb / 1024;
    return {
      maxMb,
      midMb: maxMb / 2,
      unit: "KB/s",
      topText: formatTickValue(stepKb),
      midText: formatTickValue(stepKb / 2),
    };
  }

  let stepMb = NICE_MB_STEPS.find((s) => s >= targetMb);
  if (stepMb === undefined) {
    // Beyond 10,000 MB/s: round up to nearest 5,000
    stepMb = Math.ceil(targetMb / 5000) * 5000;
  }

  return {
    maxMb: stepMb,
    midMb: stepMb / 2,
    unit: "MB/s",
    topText: formatTickValue(stepMb),
    midText: formatTickValue(stepMb / 2),
  };
}

/**
 * Format a speed value (in MB/s) cleanly with auto-selected unit.
 */
export function formatChartSpeed(mbPerSec: number): { value: string; unit: "KB/s" | "MB/s" } {
  const v = Number.isFinite(mbPerSec) && mbPerSec > 0 ? mbPerSec : 0;
  if (v > 0 && v < 1) {
    const kb = v * 1024;
    return {
      value: kb >= 100 ? kb.toFixed(0) : kb.toFixed(1),
      unit: "KB/s",
    };
  }
  return {
    value: v >= 100 ? v.toFixed(1) : v.toFixed(2),
    unit: "MB/s",
  };
}

/**
 * Compute current, peak, peak index, and active average (mean of positive samples)
 * so initial zero-speed spin-up samples don't artificially drag down the average.
 */
export function computeSpeedStats(samples: readonly number[]): SpeedStats {
  if (samples.length === 0) {
    return { current: 0, peak: 0, peakIndex: -1, average: 0 };
  }

  let peak = 0;
  let peakIndex = 0;
  let positiveSum = 0;
  let positiveCount = 0;

  for (let i = 0; i < samples.length; i++) {
    const raw = samples[i];
    const v = Number.isFinite(raw) && raw > 0 ? raw : 0;
    if (v > peak) {
      peak = v;
      peakIndex = i;
    }
    if (v > 0) {
      positiveSum += v;
      positiveCount += 1;
    }
  }

  const last = samples[samples.length - 1];
  const current = Number.isFinite(last) && last > 0 ? last : 0;
  const average = positiveCount > 0 ? positiveSum / positiveCount : 0;

  return { current, peak, peakIndex, average };
}

/**
 * Build Fritsch–Carlson monotone cubic Hermite spline SVG paths.
 * Guarantees monotonicity between adjacent points — flat zero regions stay
 * strictly flat and spikes never overshoot below baselineY or above peaks.
 */
export function buildMonotonePaths(
  points: readonly ChartPoint[],
  baselineY: number
): { linePath: string; areaPath: string } {
  const n = points.length;
  if (n === 0) return { linePath: "", areaPath: "" };

  const fmt = (v: number) => v.toFixed(2);

  if (n === 1) {
    const p = points[0];
    return {
      linePath: `M ${fmt(p.x)} ${fmt(p.y)}`,
      areaPath: "",
    };
  }

  if (n === 2) {
    const [p0, p1] = points;
    const linePath = `M ${fmt(p0.x)} ${fmt(p0.y)} L ${fmt(p1.x)} ${fmt(p1.y)}`;
    const areaPath = `${linePath} L ${fmt(p1.x)} ${fmt(baselineY)} L ${fmt(p0.x)} ${fmt(baselineY)} Z`;
    return { linePath, areaPath };
  }

  // Secant slopes d[i] and intervals h[i]
  const h = new Array<number>(n - 1);
  const d = new Array<number>(n - 1);
  for (let i = 0; i < n - 1; i++) {
    h[i] = points[i + 1].x - points[i].x;
    d[i] = h[i] !== 0 ? (points[i + 1].y - points[i].y) / h[i] : 0;
  }

  // Initial tangents m[i]
  const m = new Array<number>(n);
  m[0] = d[0];
  m[n - 1] = d[n - 2];
  for (let i = 1; i < n - 1; i++) {
    if (d[i - 1] * d[i] <= 0) {
      m[i] = 0;
    } else {
      m[i] = (d[i - 1] + d[i]) / 2;
    }
  }

  // Fritsch–Carlson monotonicity clamp
  for (let i = 0; i < n - 1; i++) {
    if (d[i] === 0) {
      m[i] = 0;
      m[i + 1] = 0;
    } else {
      const alpha = m[i] / d[i];
      const beta = m[i + 1] / d[i];
      const hyp = Math.hypot(alpha, beta);
      if (hyp > 3) {
        const tau = 3 / hyp;
        m[i] = tau * alpha * d[i];
        m[i + 1] = tau * beta * d[i];
      }
    }
  }

  // Emit cubic Bezier segments
  let linePath = `M ${fmt(points[0].x)} ${fmt(points[0].y)}`;
  for (let i = 0; i < n - 1; i++) {
    const p0 = points[i];
    const p1 = points[i + 1];
    const dx = h[i] / 3;
    const cp1x = p0.x + dx;
    const cp1y = p0.y + m[i] * dx;
    const cp2x = p1.x - dx;
    const cp2y = p1.y - m[i + 1] * dx;
    linePath += ` C ${fmt(cp1x)} ${fmt(cp1y)}, ${fmt(cp2x)} ${fmt(cp2y)}, ${fmt(p1.x)} ${fmt(p1.y)}`;
  }

  const first = points[0];
  const last = points[n - 1];
  const areaPath = `${linePath} L ${fmt(last.x)} ${fmt(baselineY)} L ${fmt(first.x)} ${fmt(baselineY)} Z`;

  return { linePath, areaPath };
}

/**
 * Strip Windows extended-length path prefixes (`\\?\` / `\\?\UNC\`) for clean UI display.
 */
export function cleanDisplayPath(rawPath: string): string {
  if (!rawPath) return "";
  if (rawPath.startsWith("\\\\?\\UNC\\")) {
    return "\\\\" + rawPath.slice(8);
  }
  if (rawPath.startsWith("\\\\?\\")) {
    return rawPath.slice(4);
  }
  return rawPath;
}
