// Behaviour ported from TanStack Table's column features; see
// clone_reference/tanstack-table and src/lib/columnLayout.ts.
import assert from "node:assert/strict";
import {
  autoFitColumn,
  canHide,
  canReorder,
  canResize,
  columnSize,
  defaultState,
  dropToWidth,
  fitLayout,
  fitToWidth,
  gridTemplate,
  isDefaultState,
  isFlexing,
  minTableWidth,
  moveColumn,
  normalizeState,
  setColumnSize,
  toggleColumn,
  visibleColumns,
  type ColumnDef,
} from "../src/lib/columnLayout.ts";
import {
  DOWNLOAD_COLUMNS,
  EXPLORE_COLUMNS,
  HISTORY_COLUMNS,
  LOCATION_COLUMNS,
  PROXY_COLUMNS,
} from "../src/figma/ui/downloadColumns.ts";

const defs: ColumnDef[] = [
  { id: "select", title: "", size: 36, minSize: 36, maxSize: 36, locked: true },
  { id: "name", title: "File", minSize: 200, flex: true, sortKey: "name" },
  { id: "status", title: "Status", size: 104, minSize: 76, maxSize: 260 },
  { id: "speed", title: "Speed", size: 100, minSize: 70, maxSize: 220, sortKey: "speed" },
  { id: "size", title: "Size", size: 70, minSize: 52, maxSize: 180, sortKey: "size" },
  { id: "host", title: "Host", size: 110, minSize: 70, hiddenByDefault: true },
  { id: "actions", title: "", size: 64, minSize: 64, maxSize: 64, locked: true, pinEnd: true },
];

const base = defaultState(defs);
assert.equal(base.order.join(","), "select,name,status,speed,size,host,actions");
assert.deepEqual(base.hidden, ["host"], "optional columns start hidden");
assert.equal(gridTemplate(defs, base), "36px minmax(200px, 1fr) 104px 100px 70px 64px");
assert.equal(minTableWidth(defs, base), 36 + 200 + 104 + 100 + 70 + 64);

// ── what can be touched ───────────────────────────────────────────────────
// Affordance columns expose no resize grip; that stray divider beside "File"
// was a locked column advertising a resize it never performed.
assert.equal(canResize(defs[0]), false, "locked columns are not resizable");
assert.equal(canResize(defs[1]), true, "the flexible column can be pinned by dragging it");
assert.equal(canResize(defs[2]), true);
assert.equal(canHide(defs[0]), false);
assert.equal(canReorder(defs[6]), false);

// ── resize clamps, and never hides ────────────────────────────────────────
assert.equal(setColumnSize(defs, base, "status", 140).sizing.status, 140);
assert.equal(setColumnSize(defs, base, "status", 10).sizing.status, 76,
  "dragging far left stops at the minimum instead of removing the column");
assert.deepEqual(setColumnSize(defs, base, "status", 10).hidden, base.hidden,
  "resizing never changes which columns are shown");
assert.equal(setColumnSize(defs, base, "status", 9999).sizing.status, 260, "resize stops at the maximum");
assert.deepEqual(setColumnSize(defs, base, "select", 200), base, "locked columns ignore resizes");
// Dragging the flexible column pins it, exactly like the Name column in Explorer.
const pinned = setColumnSize(defs, base, "name", 500);
assert.equal(pinned.sizing.name, 500);
assert.equal(isFlexing(defs[1], base), true, "it absorbs the slack until it is dragged");
assert.equal(isFlexing(defs[1], pinned), false, "after dragging it keeps the width it was given");
assert.equal(gridTemplate(defs, pinned), "36px 500px 104px 100px 70px minmax(64px, 1fr)");
assert.equal(minTableWidth(defs, pinned) > minTableWidth(defs, base), true,
  "a pinned wide column makes the table scroll instead of squeezing the rest");
assert.deepEqual(setColumnSize(defs, base, "status", Number.NaN), base, "a bad value is ignored");

// A drag applies the total delta to the size captured at pointer-down, so
// repeated moves land on an absolute size rather than compounding.
const startSize = columnSize(defs[2], base);
let dragged = base;
for (const delta of [10, 25, 60, 45]) {
  dragged = setColumnSize(defs, dragged, "status", startSize + delta);
}
assert.equal(dragged.sizing.status, startSize + 45, "the last position wins; deltas never accumulate");

// ── show / hide ───────────────────────────────────────────────────────────
const hidden = toggleColumn(defs, base, "speed");
assert.deepEqual(hidden.hidden.sort(), ["host", "speed"]);
assert.equal(visibleColumns(defs, hidden).some((def) => def.id === "speed"), false);
assert.equal(gridTemplate(defs, hidden), "36px minmax(200px, 1fr) 104px 70px 64px");
assert.equal(toggleColumn(defs, hidden, "speed").hidden.includes("speed"), false, "toggling again brings it back");
assert.equal(toggleColumn(defs, base, "host").hidden.includes("host"), false, "hidden optional columns can be shown");
assert.deepEqual(toggleColumn(defs, base, "select"), base, "locked columns never hide");
// The last content column stays: an empty table helps nobody.
let stripped = base;
for (const id of ["status", "speed", "size", "name"]) stripped = toggleColumn(defs, stripped, id);
assert.equal(visibleColumns(defs, stripped).filter((def) => !def.locked).length >= 1, true);

// ── reorder ───────────────────────────────────────────────────────────────
assert.equal(moveColumn(defs, base, "size", "status").order.join(","),
  "select,name,size,status,speed,host,actions");
assert.equal(moveColumn(defs, base, "status", null).order.join(","),
  "select,name,speed,size,host,status,actions", "a null target moves the column to the end of the scrollable columns");
assert.deepEqual(moveColumn(defs, base, "select", "name"), base, "locked columns never move");
assert.deepEqual(moveColumn(defs, base, "status", "actions"), moveColumn(defs, base, "status", null));

// ── auto-fit ──────────────────────────────────────────────────────────────
assert.equal(autoFitColumn(defs, base, "size", 120).sizing.size, 120);
assert.equal(autoFitColumn(defs, base, "size", 12).sizing.size, 52, "auto-fit respects the minimum");

// ── saved layouts survive column changes ──────────────────────────────────
const saved = { order: ["name", "status", "gone", "select"], sizing: { status: 200, gone: 90 }, hidden: ["gone"] };
const normalized = normalizeState(defs, saved);
assert.equal(normalized.order.includes("gone"), false, "columns that no longer exist are dropped");
assert.equal(normalized.order.length, defs.length, "columns added since the save reappear");
assert.equal(normalizeState(defs, { order: ["select", "name", "actions", "status"] }).order.at(-1), "actions");
assert.equal(normalized.sizing.status, 200, "saved sizes are kept");
assert.equal(normalized.sizing.gone, undefined);
assert.deepEqual(normalized.hidden, ["host"], "a newly added optional column keeps its default");
assert.equal(normalizeState(defs, { sizing: { status: 5 } }).sizing.status, 76, "saved sizes clamp to the minimum");
assert.deepEqual(normalizeState(defs, null), base);

const withoutSpeed = { order: ["select", "name", "status", "size", "actions"], sizing: {}, hidden: [] };
assert.equal(normalizeState(defs, withoutSpeed).order.join(","), "select,name,status,speed,size,host,actions",
  "a column added later slots in beside its neighbour");

// ── adaptive fit ──────────────────────────────────────────────────────────
assert.deepEqual(fitToWidth(defs, base, 1400), base, "a wide table keeps its default sizes");
const squeezed = fitToWidth(defs, base, 535);
assert.ok(minTableWidth(defs, squeezed) <= 535, "a narrow table fits when minimum widths allow it");
assert.deepEqual(base.sizing, {}, "fitting defaults does not change saved preferences");
const manual = setColumnSize(defs, base, "status", 200);
const roomy = fitToWidth(defs, manual, 690);
assert.equal(columnSize(defs[2], roomy), 200, "a sized track keeps its width while default tracks can give way");
assert.ok(minTableWidth(defs, roomy) <= 690);
const tight = fitToWidth(defs, manual, 540);
assert.ok(minTableWidth(defs, tight) <= 540, "a sized track gives way rather than pushing columns off the edge");
assert.equal(manual.sizing.status, 200, "and its saved width is untouched");
// Widths dragged in a maximised window, reopened in the default one.
const wide = setColumnSize(defs, setColumnSize(defs, base, "name", 900), "status", 200);
const reopened = fitToWidth(defs, wide, 800);
assert.ok(minTableWidth(defs, reopened) <= 800, "a dragged name column gives way first");
assert.ok(columnSize(defs[1], reopened) > columnSize(defs[2], reopened), "and is still the widest column");
assert.deepEqual(fitToWidth(defs, wide, 2000), wide, "and the widths return with the space");
const narrow = fitToWidth(defs, manual, 420);
assert.equal(columnSize(defs[6], narrow), 64, "row actions keep their full width");
assert.ok(minTableWidth(defs, narrow) > 420, "the remaining columns can scroll when they cannot fit");
for (const def of defs) {
  if (!canResize(def)) continue;
  assert.equal(columnSize(def, squeezed) >= (def.minSize ?? 0), true, `${def.id} never shrinks past its minimum`);
}

// A very narrow window drops low-priority columns instead of scrolling.
const droppable = defs.map((d) => (d.id === "speed" ? { ...d, dropOrder: 1 } : d.id === "size" ? { ...d, dropOrder: 2 } : d));
assert.deepEqual(dropToWidth(droppable, base, 600).hidden, ["host"], "nothing drops while the minimums fit");
assert.deepEqual(dropToWidth(droppable, base, 440).hidden, ["host", "speed"]);
assert.deepEqual(base.hidden, ["host"], "the saved columns are untouched");

// ── the app's real tables in the default 1180×780 window ──────────────────
// Measured in the dev UI: Downloads, History, Captchas and Proxies get 986px
// there, Explore beside its Filters panel 738px. None of them may scroll sideways, with
// default widths or with widths dragged in a maximised window, and fitting
// must never rewrite what was saved.
const ROW_INSET = 24;
const roomFor = (width: number) => () => width - ROW_INSET;
const tables = { DOWNLOAD_COLUMNS, EXPLORE_COLUMNS, HISTORY_COLUMNS, PROXY_COLUMNS, LOCATION_COLUMNS };
for (const [name, tableDefs] of Object.entries(tables)) {
  const start = defaultState(tableDefs);
  let maximised = start;
  for (const def of tableDefs) {
    if (canResize(def)) maximised = setColumnSize(tableDefs, maximised, def.id, (def.size ?? def.minSize ?? 150) * 2);
  }
  const savedSizing = { ...maximised.sizing };
  for (const width of [986, 700]) {
    for (const [label, saved] of [["default", start], ["maximised", maximised]] as const) {
      const fitted = fitLayout(tableDefs, saved, roomFor(width));
      assert.equal(fitted.overflows, false, `${name} (${label} widths) fits ${width}px without a horizontal scrollbar`);
      assert.ok(fitted.columns.some((def) => def.flex), `${name} keeps its name column at ${width}px`);
    }
  }
  assert.deepEqual(maximised.sizing, savedSizing, `${name}: fitting never rewrites the saved widths`);
  assert.deepEqual(fitLayout(tableDefs, maximised, roomFor(6000)).state, maximised, `${name}: the saved widths return with the space`);
}
// While a column is dragged it keeps the width under the cursor; the others give way.
const everySized = DOWNLOAD_COLUMNS.reduce(
  (state, def) => (canResize(def) && !def.flex ? setColumnSize(DOWNLOAD_COLUMNS, state, def.id, (def.size ?? 100) * 2) : state),
  setColumnSize(DOWNLOAD_COLUMNS, defaultState(DOWNLOAD_COLUMNS), "name", 260),
);
const dragging = setColumnSize(DOWNLOAD_COLUMNS, everySized, "status", 300);
const held = fitLayout(DOWNLOAD_COLUMNS, dragging, roomFor(986), "status");
assert.equal(held.state.sizing.status, 300, "the dragged column follows the cursor");
assert.equal(held.overflows, false, "and the rest still fit");
assert.ok(fitLayout(DOWNLOAD_COLUMNS, dragging, roomFor(986)).state.sizing.status < 300,
  "without the hold it would have been squeezed with the others");

assert.equal(isDefaultState(defs, base), true);
assert.equal(isDefaultState(defs, setColumnSize(defs, base, "name", 200)), false);
assert.equal(isDefaultState(defs, setColumnSize(defs, base, "status", 140)), false);

console.log("Column layout tests passed");
