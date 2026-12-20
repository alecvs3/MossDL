import assert from "node:assert/strict";
import {
  buildShortSelector,
  clampTooltipPosition,
  describeElement,
  detectViolations,
  extractReactInfo,
  extractSourceHintFromStack,
  formatElementRef,
  parseDragAttr,
  resolveEffectiveDragState,
  type InspectedElementRef,
} from "../src/lib/livewire/xray.ts";
import {
  computeDistanceSegments,
  contrastRatio,
  extractSafeProps,
  parseRgba,
} from "../src/lib/livewire/xrayAudit.ts";

// Drag attribute parsing
assert.equal(parseDragAttr(null), "none");
assert.equal(parseDragAttr("false"), "no-drag");
assert.equal(parseDragAttr(""), "drag");
assert.equal(parseDragAttr("true"), "drag");

// Violation detection
assert.deepEqual(
  detectViolations(true, "drag", { x: 0, y: 0, width: 24, height: 24 }),
  ["interactive-in-drag"],
);
assert.deepEqual(
  detectViolations(true, "no-drag", { x: 0, y: 0, width: 24, height: 24 }),
  [],
);
assert.deepEqual(
  detectViolations(false, "drag", { x: 0, y: 0, width: 0, height: 24 }),
  ["zero-size"],
);
assert.deepEqual(
  detectViolations(true, "drag", { x: 0, y: 0, width: 0, height: 0 }),
  ["interactive-in-drag", "zero-size"],
);

// React 19 _debugStack source extraction
const sampleStack = [
  "Error: react-stack-top-frame",
  "    at XRayOverlay (http://localhost:1420/src/lib/livewire/XRayOverlay.tsx?t=123:55:9)",
  "    at div (http://localhost:1420/node_modules/.vite/deps/react.js:12:4)",
  "    at DownloadsTable (http://localhost:1420/src/components/DownloadsTable.tsx?t=999:142:18)",
].join("\n");
assert.equal(
  extractSourceHintFromStack(sampleStack),
  "src/components/DownloadsTable.tsx:142:18",
);
assert.equal(
  extractSourceHintFromStack("at App (http://localhost:1420/node_modules/pkg/index.js:1:1)"),
  null,
);

// Tooltip viewport clamping
assert.deepEqual(clampTooltipPosition({ left: 100, top: 80, height: 30 }, 200, 20, 1280, 720), {
  left: 100,
  top: 54,
});
// Near top flips below
assert.deepEqual(clampTooltipPosition({ left: 100, top: 4, height: 24 }, 200, 20, 1280, 720), {
  left: 100,
  top: 34,
});
// Near right edge clamps inward
assert.deepEqual(clampTooltipPosition({ left: 1200, top: 100, height: 24 }, 240, 20, 1280, 720), {
  left: 1034,
  top: 74,
});
// Near left edge clamps to margin
assert.deepEqual(clampTooltipPosition({ left: -20, top: 100, height: 24 }, 200, 20, 1280, 720), {
  left: 6,
  top: 74,
});

// Minimal Element stub tests for selector, effective drag state, and React Fiber walk
function stubEl(opts: {
  tagName: string;
  id?: string;
  className?: string;
  attrs?: Record<string, string>;
  parent?: unknown;
  children?: unknown[];
  closestMap?: Record<string, unknown>;
  extra?: Record<string, unknown>;
}): Element {
  const el: Record<string, unknown> = {
    tagName: opts.tagName.toUpperCase(),
    id: opts.id ?? "",
    className: opts.className ?? "",
    parentElement: opts.parent ?? null,
    children: opts.children ?? [],
    getAttribute: (name: string) => opts.attrs?.[name] ?? null,
    closest: (selector: string) => opts.closestMap?.[selector] ?? null,
    ...opts.extra,
  };
  return el as unknown as Element;
}

const titlebar = stubEl({
  tagName: "header",
  id: "titlebar",
  attrs: { "data-tauri-drag-region": "true" },
});
const pauseBtn = stubEl({
  tagName: "button",
  attrs: { "data-testid": "pause-btn" },
  parent: titlebar,
  closestMap: { "[data-tauri-drag-region]": titlebar },
  extra: {
    __reactFiber$abc: {
      type: function PauseButton() {},
      _debugStack: { stack: "at PauseButton (http://localhost:1420/src/components/Titlebar.tsx?t=1:44:7)" },
      return: {
        type: { displayName: "DevHud" },
        return: {
          type: { displayName: "AppShell" },
          return: null,
        },
      },
    },
  },
});

assert.equal(buildShortSelector(pauseBtn), '[data-testid="pause-btn"]');
assert.deepEqual(resolveEffectiveDragState(pauseBtn), { state: "drag", source: "#titlebar" });
assert.deepEqual(extractReactInfo(pauseBtn), {
  reactStack: ["PauseButton", "AppShell"],
  sourceHint: "src/components/Titlebar.tsx:44:7",
  reactProps: {},
});

// X-Ray v2 contrast, safe props, extra violations, and distance ruler
const white = parseRgba("rgb(255, 255, 255)")!;
const darkBg = parseRgba("rgb(15, 23, 42)")!;
assert.ok(contrastRatio(white, darkBg) > 15);
assert.deepEqual(
  extractSafeProps({ variant: "primary", disabled: true, onClick: () => {}, apiKey: "secret", label: "a".repeat(100), size: 14 }),
  { variant: "primary", disabled: true, size: 14 },
);
assert.deepEqual(
  detectViolations(true, "no-drag", { x: 0, y: 0, width: 20, height: 20 }, {
    occluded: true,
    clipped: true,
    missingName: true,
    nestedInteractive: true,
    pointerEventsNone: true,
    lowContrast: true,
  }),
  [
    "occluded-control",
    "clipped-overflow",
    "missing-accessible-name",
    "nested-interactive",
    "pointer-events-none-control",
    "low-contrast",
  ],
);
assert.deepEqual(
  computeDistanceSegments({ x: 0, y: 0, width: 50, height: 20 }, { x: 80, y: 40, width: 20, height: 20 }),
  [
    { axis: "h", x1: 50, y1: 10, x2: 80, y2: 10, px: 30 },
    { axis: "v", x1: 25, y1: 20, x2: 25, y2: 40, px: 20 },
  ],
);

// Safe non-DOM describeElement fallback
assert.equal(describeElement(null), "window");

// Formatting modes
const sampleRef: InspectedElementRef = {
  label: "[data-testid=pause-btn]",
  selector: '[data-testid="pause-btn"]',
  tag: "button",
  role: "button",
  name: "Pause",
  col: "actions",
  testId: "pause-btn",
  rect: { x: 1120, y: 12, width: 28, height: 28 },
  viewport: { width: 1280, height: 720, dpr: 1 },
  dragState: "drag",
  dragSource: "#titlebar",
  interactive: true,
  glass: true,
  violations: ["interactive-in-drag"],
  reactStack: ["PauseButton", "AppShell"],
  sourceHint: "src/components/Titlebar.tsx:44:7",
  styles: { display: "flex", backdropFilter: "blur(8px)" },
  lastInteractionId: "ix-14",
  activeTab: "Downloads",
  openDialogs: 0,
  capturedAt: "2026-12-19T22:40:00.000Z",
};

assert.equal(formatElementRef(sampleRef, "selector"), '[data-testid="pause-btn"]');
assert.equal(JSON.parse(formatElementRef(sampleRef, "json")).selector, '[data-testid="pause-btn"]');

const aiCard = formatElementRef(sampleRef, "ai");
assert.ok(aiCard.includes("[UI Ref] [data-testid=pause-btn]"));
assert.ok(aiCard.includes('Selector: [data-testid="pause-btn"] (role=button, col=actions, testid=pause-btn)'));
assert.ok(aiCard.includes("React:    PauseButton > AppShell (src/components/Titlebar.tsx:44:7)"));
assert.ok(aiCard.includes("Drag:     drag (from #titlebar)"));
assert.ok(aiCard.includes("Flags:    WARN:interactive-in-drag, glass"));
assert.ok(aiCard.includes("Styles:   display=flex, backdropFilter=blur(8px)"));
assert.ok(aiCard.includes("Last IX:  ix-14"));

// Minimal ref omits empty optional sections
const minimalRef: InspectedElementRef = {
  ...sampleRef,
  role: null,
  col: null,
  testId: null,
  dragState: "none",
  dragSource: null,
  glass: false,
  violations: [],
  reactStack: [],
  sourceHint: null,
  styles: {},
  lastInteractionId: null,
  activeTab: null,
};
const minimalCard = formatElementRef(minimalRef, "ai");
assert.ok(!minimalCard.includes("React:"));
assert.ok(!minimalCard.includes("Flags:"));
assert.ok(!minimalCard.includes("Styles:"));
assert.ok(!minimalCard.includes("Last IX:"));

console.log("livewire xray tests passed");
