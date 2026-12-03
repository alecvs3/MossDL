import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { isFailedPart, isPausablePart, isResumablePart, isRunningPart } from "../src/figma/packageActions.ts";

const part = (status: string, rawState?: string, stage?: string) => ({ status, rawState, stage }) as never;

// Pause reaches every part the engine is working on, not only those streaming bytes.
for (const [status, raw, stage] of [
  ["downloading", "downloading", undefined],
  ["queued", "resolving", "resolving_metadata"],
  ["queued", "preflight", undefined],
  ["queued", "retrying", undefined],
  ["needs_user", "needs_user", "captcha_solving"],
  ["queued", "queued", "hoster_wait_timer"],
] as const) {
  assert.equal(isPausablePart(part(status, raw, stage)), true, `${raw}/${stage ?? "-"} can be paused`);
}
assert.equal(isRunningPart(part("queued", "queued")), false, "a part only waiting to start is not running");
assert.equal(isRunningPart(part("queued", "resolving", "resolving_metadata")), true);
for (const status of ["completed", "error", "cancelled", "paused"]) {
  assert.equal(isPausablePart(part(status)), false, `${status} is not paused again`);
}
assert.equal(isPausablePart(part("downloading", "postprocessing", "unraring_extracting")), false, "extraction is not paused");

// Retry on several parts restarts the failed ones and keeps the finished ones.
const pkg = [part("completed"), part("error"), part("cancelled"), part("downloading"), part("paused")];
assert.equal(pkg.filter(isFailedPart).length, 2);
assert.equal(pkg.filter(isResumablePart).length, 1);

// The package header, menu and selection bar all go through these helpers.
for (const file of ["components/DownloadPackageRow.tsx", "components/downloadMenu.ts", "pages/DownloadsPage.tsx"]) {
  const source = readFileSync(new URL(`../src/figma/${file}`, import.meta.url), "utf8");
  assert.match(source, /from "\.\.\/packageActions"/, `${file} uses the shared package action rules`);
}
const menu = readFileSync(new URL("../src/figma/components/downloadMenu.ts", import.meta.url), "utf8");
assert.match(menu, /Retry failed parts \(\$\{failed\}\)/, "a package menu offers retrying only its failed parts");

console.log("Package action tests passed");
