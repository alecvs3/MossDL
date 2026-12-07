import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  canOpenDownloadedFile,
  resolveDownloadFilePath,
  resolveDownloadFolderPath,
} from "../src/lib/filePaths.ts";
import {
  buildVisualRows,
  buildVisualTaskOrder,
  computePackageSelection,
  findActiveRowIndex,
} from "../src/lib/downloadSelection.ts";
import { resolveTargetIds } from "../src/lib/rangeSelection.ts";

// ── File & folder path resolution ──────────────────────────────────────────
assert.equal(
  resolveDownloadFilePath({ name: "movie.mkv", destination: "C:\\Downloads" }),
  "C:\\Downloads\\movie.mkv"
);
assert.equal(
  resolveDownloadFilePath({ name: "movie.mkv", destination: "C:\\Downloads\\" }),
  "C:\\Downloads\\movie.mkv"
);
assert.equal(
  resolveDownloadFilePath({ name: "movie.mkv", destination: "C:\\Downloads\\movie.mkv" }),
  "C:\\Downloads\\movie.mkv",
  "does not double-append filename when destination already includes it"
);
assert.equal(
  resolveDownloadFilePath({ name: "archive.part01.rar", destination: "C:\\" }),
  "C:\\archive.part01.rar",
  "preserves Windows drive root"
);
assert.equal(
  resolveDownloadFilePath({ name: "readme.txt", destination: "/home/user/dl" }),
  "/home/user/dl/readme.txt"
);
assert.equal(
  resolveDownloadFilePath({ name: "movie.mkv", destination: "" }, "D:\\Fallback"),
  "D:\\Fallback\\movie.mkv"
);
assert.equal(resolveDownloadFilePath({ name: "movie.mkv", destination: "" }), null);

assert.equal(
  resolveDownloadFolderPath({ name: "movie.mkv", destination: "C:\\Downloads\\movie.mkv" }),
  "C:\\Downloads"
);
assert.equal(
  resolveDownloadFolderPath({ name: "movie.mkv", destination: "C:\\Downloads" }),
  "C:\\Downloads"
);
assert.equal(
  resolveDownloadFolderPath({ name: "movie.mkv", destination: "C:\\movie.mkv" }),
  "C:\\"
);

assert.equal(canOpenDownloadedFile({ name: "a.zip", destination: "C:\\dl", status: "completed" }), true);
assert.equal(canOpenDownloadedFile({ name: "a.zip", destination: "C:\\dl", status: "downloading" }), false);
assert.equal(canOpenDownloadedFile({ name: "a.zip", destination: "", status: "completed" }), false);
assert.equal(canOpenDownloadedFile({ name: "a.zip", destination: "", status: "completed" }, "C:\\dl"), true);

// ── Visual row & multi-file package selection ──────────────────────────────
const groups = [
  {
    key: "completed",
    packages: [
      { key: "pkg-a", name: "GameArchive", tasks: [{ id: "p1" }, { id: "p2" }, { id: "p3" }] },
    ],
    standaloneItems: [{ id: "s1" }, { id: "s2" }],
  },
];

const collapsedRows = buildVisualRows(groups, {}, { "pkg-a": true });
assert.equal(collapsedRows.length, 3);
assert.equal(collapsedRows[0].kind, "package");
assert.equal(collapsedRows[1].kind, "task");

const expandedRows = buildVisualRows(groups, {}, { "pkg-a": false });
assert.equal(expandedRows.length, 6);
assert.equal(expandedRows[1].kind === "task" && expandedRows[1].packageKey, "pkg-a");

const visualOrder = buildVisualTaskOrder(groups, {});
assert.deepEqual(visualOrder, ["p1", "p2", "p3", "s1", "s2"]);

// Plain click on package parent selects all its parts so Delete acts on the whole package.
const plainClick = computePackageSelection({
  packageTaskIds: ["p1", "p2", "p3"],
  selectedIds: [],
  visualTaskOrder: visualOrder,
  anchorId: null,
  ctrlOrMeta: false,
  shift: false,
});
assert.deepEqual(plainClick.selectedIds, ["p1", "p2", "p3"]);
assert.equal(plainClick.focusedId, "p1");
assert.deepEqual(resolveTargetIds(plainClick.selectedIds, plainClick.focusedId, visualOrder), ["p1", "p2", "p3"]);

// Ctrl+Click toggles the package out when already selected.
const ctrlUnselect = computePackageSelection({
  packageTaskIds: ["p1", "p2", "p3"],
  selectedIds: ["p1", "p2", "p3", "s1"],
  visualTaskOrder: visualOrder,
  anchorId: "s1",
  ctrlOrMeta: true,
  shift: false,
});
assert.deepEqual(ctrlUnselect.selectedIds, ["s1"]);

// Shift+Click from standalone s2 up to pkg-a selects everything between them inclusive.
const shiftRange = computePackageSelection({
  packageTaskIds: ["p1", "p2", "p3"],
  selectedIds: ["s2"],
  visualTaskOrder: visualOrder,
  anchorId: "s2",
  ctrlOrMeta: false,
  shift: true,
});
assert.deepEqual(new Set(shiftRange.selectedIds), new Set(["p1", "p2", "p3", "s1", "s2"]));

// Active row index resolves collapsed package header when its first part is focused.
assert.equal(findActiveRowIndex(collapsedRows, "p1", ["p1", "p2", "p3"]), 0);
assert.equal(findActiveRowIndex(expandedRows, "p2", []), 2);

// Verify shared file-action & selection helpers are wired across views (no duplicate paths).
const sheetSrc = readFileSync(new URL("../src/figma/components/DownloadSheet.tsx", import.meta.url), "utf8");
assert.match(sheetSrc, /resolveDownloadFilePath/, "DownloadSheet uses shared file path resolver");
assert.match(sheetSrc, /openDownloadedFileWith/, "DownloadSheet exposes Open with…");

const menuSrc = readFileSync(new URL("../src/figma/components/downloadMenu.ts", import.meta.url), "utf8");
assert.match(menuSrc, /Open with…/, "downloadMenu exposes Open with…");
assert.match(menuSrc, /Show in folder/, "downloadMenu exposes Show in folder");

const historySrc = readFileSync(new URL("../src/figma/pages/HistoryPage.tsx", import.meta.url), "utf8");
assert.match(historySrc, /computePackageSelection/, "HistoryPage uses shared package selection");
assert.match(historySrc, /openDownloadedFile/, "HistoryPage uses shared file actions");

console.log("File actions and selection framework tests passed");
