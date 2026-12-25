import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allEntries, searchSettings, SETTING_ENTRIES } from "../src/figma/pages/settings/settingsIndex.ts";
import { settingDefinition } from "../src/figma/settingsSchema.ts";

// Every row in Settings is searchable, and every entry still has its row.
const read = (name: string) => readFileSync(new URL(`../src/figma/pages/${name}`, import.meta.url), "utf8");
const sources = ["SettingsPage.tsx", "UpdateSettings.tsx", "AdblockSettings.tsx", "settings/MediaTab.tsx", "settings/ProxySettings.tsx"].map(read).join("\n");
const rowLabels = [
  ...sources.matchAll(/<SettingRow\b[^>]*?\b(?:settingId|label)="([^"]+)"/g),
].map((m) => m[1]);
assert.ok(rowLabels.length > 40, "the rows were found");
const indexed = new Set(SETTING_ENTRIES.map((e) => e.label));
for (const label of rowLabels) assert.ok(indexed.has(label), `Settings search has no entry for "${label}"`);
const connections = read("routes/ConnectionsSettings.tsx");
for (const entry of SETTING_ENTRIES) {
  if (entry.page || entry.tab === "accounts") continue;
  assert.ok(sources.includes(`"${entry.label}"`), `"${entry.label}" is searchable but not on the page`);
  if (entry.under) assert.ok(rowLabels.includes(entry.under), `"${entry.under}" reveals "${entry.label}"`);
}
for (const label of ["Include proxies when switching", "Connection for new downloads"]) assert.ok(connections.includes(label));
for (const entry of SETTING_ENTRIES) {
  if (!entry.toggle) continue;
  assert.equal(settingDefinition(entry.tab as never, entry.toggle)?.type, "boolean", `${entry.toggle} is an on/off setting of ${entry.tab}`);
  assert.notEqual(entry.tab, "captcha", "CAPTCHA switches need the consent on their own page");
}

const entries = allEntries([{ display_name: "MEGA", hosts: ["mega.nz", "mega.co.nz"] }]);
const find = (q: string) => searchSettings(entries, q, (tab) => tab).map((e) => e.label);
assert.equal(find("proxy")[0], "Proxy address", "a label starting with the word comes first");
assert.ok(find("zoom").includes("Interface scale"), "other words for a setting find it");
assert.ok(find("ctrl+n").includes("Add download"), "shortcuts are found by their keys");
assert.ok(find("mega.nz").includes("MEGA"), "plugins are found by site");
assert.deepEqual(find("save location"), ["Default save location"], "every word must match");
assert.deepEqual(find("zzz"), []);
assert.deepEqual(find("  "), []);

console.log("Settings search tests passed");
