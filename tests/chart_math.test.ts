import assert from "node:assert/strict";
import {
  buildMonotonePaths,
  cleanDisplayPath,
  computeNiceSpeedScale,
  computeSpeedStats,
  formatChartSpeed,
  type ChartPoint,
} from "../src/lib/chartMath.ts";

// 1. Nice speed scale: idle / zero state
{
  const s = computeNiceSpeedScale(0);
  assert.equal(s.unit, "MB/s");
  assert.equal(s.maxMb, 10);
  assert.equal(s.topText, "10");
  assert.equal(s.midText, "5");
}

// 2. Nice speed scale: avoids ugly 33 / 16.6 ticks for ~27.5 MB/s peak
{
  const s = computeNiceSpeedScale(27.5);
  assert.equal(s.unit, "MB/s");
  assert.equal(s.maxMb, 40);
  assert.equal(s.topText, "40");
  assert.equal(s.midText, "20");
}

// 3. Nice speed scale: ~24 MB/s peak lands cleanly on 30 / 15
{
  const s = computeNiceSpeedScale(24);
  assert.equal(s.unit, "MB/s");
  assert.equal(s.maxMb, 30);
  assert.equal(s.topText, "30");
  assert.equal(s.midText, "15");
}

// 4. Nice speed scale: sub-1 MB/s auto-drops to KB/s
{
  const s = computeNiceSpeedScale(0.35); // ~358 KB/s * 1.18 ≈ 423 KB/s -> 500 KB/s
  assert.equal(s.unit, "KB/s");
  assert.equal(s.topText, "500");
  assert.equal(s.midText, "250");
  assert.ok(s.maxMb > 0.35 && s.maxMb < 0.6);
}

// 5. Speed formatting
{
  assert.deepEqual(formatChartSpeed(21.52), { value: "21.52", unit: "MB/s" });
  assert.deepEqual(formatChartSpeed(145.67), { value: "145.7", unit: "MB/s" });
  assert.deepEqual(formatChartSpeed(0.5), { value: "512", unit: "KB/s" });
  assert.deepEqual(formatChartSpeed(0), { value: "0.00", unit: "MB/s" });
}

// 6. Summary stats ignore leading zeros in average
{
  const stats = computeSpeedStats([0, 0, 0, 10, 20, 30]);
  assert.equal(stats.current, 30);
  assert.equal(stats.peak, 30);
  assert.equal(stats.peakIndex, 5);
  assert.equal(stats.average, 20);
}

// 7. Monotone cubic spline: never overshoots below baselineY or above peak
{
  const baselineY = 100;
  const pts: ChartPoint[] = [
    { x: 0, y: 100 },
    { x: 20, y: 100 },
    { x: 40, y: 100 },
    { x: 60, y: 20 },
    { x: 80, y: 20 },
    { x: 100, y: 100 },
  ];
  const { linePath, areaPath } = buildMonotonePaths(pts, baselineY);
  assert.ok(linePath.startsWith("M 0.00 100.00"));
  assert.ok(areaPath.endsWith("L 100.00 100.00 L 0.00 100.00 Z"));

  // Extract all Y coordinates from cubic Bezier control points & anchors
  const nums = linePath
    .replace(/[MCL]/g, " ")
    .trim()
    .split(/[\s,]+/)
    .map(Number);
  for (let i = 1; i < nums.length; i += 2) {
    const y = nums[i];
    assert.ok(y <= baselineY + 0.01, `Control point overshot below baseline: ${y}`);
    assert.ok(y >= 20 - 0.01, `Control point overshot above peak: ${y}`);
  }
}

// 8. Windows extended-length path display cleanup
{
  assert.equal(cleanDisplayPath("\\\\?\\C:\\Users\\alecb\\Downloads"), "C:\\Users\\alecb\\Downloads");
  assert.equal(cleanDisplayPath("\\\\?\\UNC\\server\\share\\file"), "\\\\server\\share\\file");
  assert.equal(cleanDisplayPath("/home/user/Downloads"), "/home/user/Downloads");
}

console.log("chart_math.test.ts passed");
