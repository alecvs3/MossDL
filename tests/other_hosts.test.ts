// A host that stops a download: the row offers the engine's other hosts, and only then.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import type { Task } from "../src/api.ts";
import { taskToFigmaDownload } from "../src/figma/liveAdapters.ts";
import type { ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import { mirrorHosts, refusingWhy } from "../src/figma/pages/explore/exploreRefusing.ts";
import { hostName, hostStopReason, otherHosts, sharedHosts } from "../src/lib/otherHosts.ts";

const row = (overrides: Partial<Task>) => taskToFigmaDownload({
  id: "t1", source_url: "https://buzzheavier.com/abc", destination: "N:\\dl", display_name: "tool.zip",
  completed_bytes: 0, size: 10, state: "needs_user", stage: "queued", stage_detail: {}, ...overrides,
} as Task);
const captcha = (extra: Record<string, unknown>) => row({ user_action: "captcha", user_challenge: { id: "c", solver_active: false, ...extra } });

test("a host that asks for a check offers the other hosts in the engine's order", () => {
  const d = captcha({ other_hosts: ["pixeldrain.com", "gofile.io"] });
  assert.deepEqual(otherHosts(d), ["pixeldrain.com", "gofile.io"]);
  assert.equal(hostName("pixeldrain.com"), "Pixeldrain");
  assert.equal(hostName("files.example"), "files.example");
  assert.ok(hostStopReason(d));
});

test("nothing is offered while the app solves, while the answer is checked, or without another host", () => {
  assert.deepEqual(otherHosts(captcha({ solver_active: true, other_hosts: ["pixeldrain.com"] })), []);
  assert.deepEqual(otherHosts(captcha({ verifying: true, other_hosts: ["pixeldrain.com"] })), []);
  assert.deepEqual(otherHosts(captcha({})), []);
  assert.deepEqual(otherHosts(row({ state: "downloading", user_challenge: { other_hosts: ["pixeldrain.com"] } })), []);
});

test("a refused download says why and offers too", () => {
  const d = row({ state: "failed", stage: "failed", stage_detail: { failure_code: "login" }, user_challenge: { other_hosts: ["pixeldrain.com"] } });
  assert.deepEqual(otherHosts(d), ["pixeldrain.com"]);
  assert.equal(hostStopReason(d), "Sign-in needed");
});

test("a package offers only hosts all its stopped parts can use", () => {
  const parts = [captcha({ other_hosts: ["pixeldrain.com", "gofile.io"] }), captcha({ other_hosts: ["gofile.io"] }), row({ state: "queued" })];
  assert.deepEqual(sharedHosts(parts), ["gofile.io"]);
  assert.deepEqual(sharedHosts([row({ state: "queued" })]), []);
});

test("Explore marks only mirrors, and only on hosts the engine names", () => {
  const node = (host: string, mirrors: unknown[]) =>
    ({ id: host, host, type: "file", children: [], origin: { kind: "matrix", element: { mirrors } } }) as unknown as ExploreNode;
  const mirror = node("buzzheavier.com", [{ host: "pixeldrain.com" }]);
  const single = node("gofile.io", []);
  const tree = [{ ...node("site.example", []), children: [mirror, single] }] as ExploreNode[];
  assert.deepEqual(mirrorHosts(tree), ["buzzheavier.com"]);
  const refusing = { "buzzheavier.com": { why: "captcha", until: null }, "gofile.io": { why: "cooldown", until: 1 } } as const;
  assert.equal(refusingWhy(mirror, refusing), "captcha");
  assert.equal(refusingWhy(single, refusing), undefined);
});

test("rows, packages, details and the menu all offer it", () => {
  const read = (file: string) => readFileSync(new URL(`../src/figma/components/${file}`, import.meta.url), "utf8");
  for (const file of ["DownloadRow.tsx", "DownloadPackageRow.tsx", "StopNotice.tsx", "FailureNotice.tsx"]) assert.match(read(file), /<OtherHosts tasks=/, file);
  assert.match(read("downloadMenu.ts"), /sharedHosts\(targets\)/);
});
