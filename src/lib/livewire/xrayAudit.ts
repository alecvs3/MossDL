export interface RgbaColor {
  r: number;
  g: number;
  b: number;
  a: number;
}

export interface BoxSides {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

export interface DistanceSegment {
  axis: "h" | "v";
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  px: number;
}

export interface SimpleRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface StackingInfo {
  selector: string;
  zIndex: string;
  reason: string;
}

export interface ClippingInfo {
  selector: string;
  overflow: string;
  clippedSides: Array<"top" | "right" | "bottom" | "left">;
}

export interface OcclusionInfo {
  coveredBy: string;
}

const SAFE_PROP_ALLOWLIST = new Set([
  "variant",
  "size",
  "disabled",
  "active",
  "open",
  "selected",
  "checked",
  "loading",
  "status",
  "state",
  "mode",
  "page",
  "tab",
  "kind",
  "tone",
  "align",
  "placement",
]);

export function parseRgba(input: string): RgbaColor | null {
  const m = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i.exec(input.trim());
  if (!m) return null;
  return {
    r: Math.min(255, Math.max(0, Number(m[1]))),
    g: Math.min(255, Math.max(0, Number(m[2]))),
    b: Math.min(255, Math.max(0, Number(m[3]))),
    a: m[4] === undefined ? 1 : Math.min(1, Math.max(0, Number(m[4]))),
  };
}

export function compositeRgba(top: RgbaColor, under: RgbaColor): RgbaColor {
  const a = top.a + under.a * (1 - top.a);
  if (a <= 0) return { r: 0, g: 0, b: 0, a: 0 };
  return {
    r: (top.r * top.a + under.r * under.a * (1 - top.a)) / a,
    g: (top.g * top.a + under.g * under.a * (1 - top.a)) / a,
    b: (top.b * top.a + under.b * under.a * (1 - top.a)) / a,
    a,
  };
}

function channelLum(c: number): number {
  const s = c / 255;
  return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
}

export function relativeLuminance(color: RgbaColor): number {
  return 0.2126 * channelLum(color.r) + 0.7152 * channelLum(color.g) + 0.0722 * channelLum(color.b);
}

export function contrastRatio(fg: RgbaColor, bg: RgbaColor): number {
  const effFg = fg.a < 1 ? compositeRgba(fg, bg) : fg;
  const l1 = relativeLuminance(effFg);
  const l2 = relativeLuminance(bg);
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100;
}

export function resolveEffectiveBackground(el: Element): RgbaColor | null {
  const layers: RgbaColor[] = [];
  let cur: Element | null = el;
  for (let i = 0; cur && i < 20; i += 1) {
    const bg = parseRgba(window.getComputedStyle(cur).backgroundColor || "");
    if (bg && bg.a > 0) {
      layers.push(bg);
      if (bg.a >= 0.999) break;
    }
    cur = cur.parentElement;
  }
  if (layers.length === 0) return null;
  // Walk bottom-to-top to composite translucent surfaces cleanly
  let acc = layers[layers.length - 1];
  for (let i = layers.length - 2; i >= 0; i -= 1) {
    acc = compositeRgba(layers[i], acc);
  }
  if (acc.a < 0.95) return null; // glass over OS Mica/wallpaper cannot be computed reliably from DOM alone
  return acc;
}

export function parseBoxSides(top: string, right: string, bottom: string, left: string): BoxSides {
  const px = (v: string) => Math.max(0, Math.round((parseFloat(v) || 0) * 10) / 10);
  return { top: px(top), right: px(right), bottom: px(bottom), left: px(left) };
}

export function computeDistanceSegments(a: SimpleRect, b: SimpleRect): DistanceSegment[] {
  const segs: DistanceSegment[] = [];
  const aRight = a.x + a.width;
  const aBottom = a.y + a.height;
  const bRight = b.x + b.width;
  const bBottom = b.y + b.height;
  const midY = Math.round(Math.max(a.y, b.y) + Math.min(aBottom, bBottom)) / 2;
  const midX = Math.round(Math.max(a.x, b.x) + Math.min(aRight, bRight)) / 2;
  const safeY = Number.isFinite(midY) ? (aBottom < b.y || bBottom < a.y ? a.y + a.height / 2 : midY) : a.y + a.height / 2;
  const safeX = Number.isFinite(midX) ? (aRight < b.x || bRight < a.x ? a.x + a.width / 2 : midX) : a.x + a.width / 2;

  if (b.x > aRight) {
    segs.push({ axis: "h", x1: aRight, y1: safeY, x2: b.x, y2: safeY, px: Math.round(b.x - aRight) });
  } else if (a.x > bRight) {
    segs.push({ axis: "h", x1: bRight, y1: safeY, x2: a.x, y2: safeY, px: Math.round(a.x - bRight) });
  }
  if (b.y > aBottom) {
    segs.push({ axis: "v", x1: safeX, y1: aBottom, x2: safeX, y2: b.y, px: Math.round(b.y - aBottom) });
  } else if (a.y > bBottom) {
    segs.push({ axis: "v", x1: safeX, y1: bBottom, x2: safeX, y2: a.y, px: Math.round(a.y - bBottom) });
  }
  return segs.filter((s) => s.px > 0);
}

export function extractSafeProps(memoizedProps: unknown): Record<string, string | number | boolean> {
  const out: Record<string, string | number | boolean> = {};
  if (!memoizedProps || typeof memoizedProps !== "object") return out;
  const rec = memoizedProps as Record<string, unknown>;
  for (const key of Object.keys(rec)) {
    if (!SAFE_PROP_ALLOWLIST.has(key)) continue;
    const val = rec[key];
    if (typeof val === "boolean" || typeof val === "number") {
      out[key] = val;
    } else if (typeof val === "string" && val.length > 0 && val.length <= 32) {
      out[key] = val;
    }
  }
  return out;
}

export function findStackingContext(
  el: Element,
  selectorFn: (node: Element) => string,
): StackingInfo | null {
  let cur: Element | null = el;
  for (let i = 0; cur && i < 20; i += 1) {
    const cs = window.getComputedStyle(cur);
    let reason: string | null = null;
    if (cs.position !== "static" && cs.zIndex !== "auto") reason = `${cs.position}+z:${cs.zIndex}`;
    else if (parseFloat(cs.opacity) < 1) reason = `opacity:${cs.opacity}`;
    else if (cs.transform && cs.transform !== "none") reason = "transform";
    else if (cs.backdropFilter && cs.backdropFilter !== "none") reason = "backdrop-filter";
    else if (cs.isolation === "isolate") reason = "isolation:isolate";
    if (reason) {
      return { selector: selectorFn(cur), zIndex: cs.zIndex, reason };
    }
    cur = cur.parentElement;
  }
  return null;
}

export function findClippingAncestor(
  el: Element,
  rect: DOMRect,
  selectorFn: (node: Element) => string,
): ClippingInfo | null {
  let cur: Element | null = el.parentElement;
  for (let i = 0; cur && i < 16; i += 1) {
    if (cur === document.body || cur === document.documentElement) break;
    const cs = window.getComputedStyle(cur);
    const clipsX = cs.overflowX === "hidden" || cs.overflowX === "clip";
    const clipsY = cs.overflowY === "hidden" || cs.overflowY === "clip";
    if (clipsX || clipsY) {
      const pr = cur.getBoundingClientRect();
      const sides: Array<"top" | "right" | "bottom" | "left"> = [];
      if (clipsY && rect.top < pr.top - 1) sides.push("top");
      if (clipsY && rect.bottom > pr.bottom + 1) sides.push("bottom");
      if (clipsX && rect.left < pr.left - 1) sides.push("left");
      if (clipsX && rect.right > pr.right + 1) sides.push("right");
      if (sides.length > 0) {
        return {
          selector: selectorFn(cur),
          overflow: cs.overflow || `${cs.overflowX}/${cs.overflowY}`,
          clippedSides: sides,
        };
      }
    }
    cur = cur.parentElement;
  }
  return null;
}

export function probeOcclusion(
  el: Element,
  rect: DOMRect,
  hudSelector: string,
  describeFn: (node: Element) => string,
): OcclusionInfo | null {
  if (rect.width < 2 || rect.height < 2 || typeof document.elementsFromPoint !== "function") return null;
  const cx = Math.min(window.innerWidth - 1, Math.max(0, rect.left + rect.width / 2));
  const cy = Math.min(window.innerHeight - 1, Math.max(0, rect.top + rect.height / 2));
  const stack = document.elementsFromPoint(cx, cy).filter((node) => !node.closest(hudSelector));
  const top = stack[0];
  if (!top) return null;
  if (top === el || el.contains(top) || top.contains(el)) return null;
  return { coveredBy: describeFn(top) };
}
