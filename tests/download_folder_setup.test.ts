// The setup wizard's folder choice: only a different, usable folder is ever saved.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { chooseDownloadFolder } from "../src/lib/downloadFolder.ts";

const CURRENT = "C:\\Users\\me\\downloads";

function run(picked: string | null, check: { valid: boolean; error?: string } = { valid: true }, saveError?: Error) {
  const saved: string[] = [];
  const checked: string[] = [];
  const choice = chooseDownloadFolder({
    current: CURRENT,
    pick: async () => picked,
    validate: async (folder) => { checked.push(folder); return check; },
    save: async (folder) => { if (saveError) throw saveError; saved.push(folder); },
  });
  return choice.then((result) => ({ result, saved, checked }));
}

test("picking the current folder again saves nothing", async () => {
  assert.deepEqual(await run(CURRENT), { result: { status: "kept" }, saved: [], checked: [] });
});

test("a picked folder is checked and saved once", async () => {
  assert.deepEqual(await run("D:\\Games"), {
    result: { status: "saved", folder: "D:\\Games" }, saved: ["D:\\Games"], checked: ["D:\\Games"],
  });
});

test("a cancelled picker keeps the old folder", async () => {
  assert.deepEqual(await run(null), { result: { status: "kept" }, saved: [], checked: [] });
});

test("an unusable folder is reported and never saved", async () => {
  const { result, saved } = await run("E:\\gone", { valid: false, error: "directory is not writable" });
  assert.deepEqual(result, { status: "unusable", reason: "directory is not writable" });
  assert.deepEqual(saved, []);
});

test("a failed save is reported, not swallowed", async () => {
  const { result } = await run("D:\\Games", { valid: true }, new Error("engine unavailable"));
  assert.deepEqual(result, { status: "unusable", reason: "engine unavailable" });
});

const source = (path: string) => readFileSync(new URL(`../src/figma/${path}`, import.meta.url), "utf8");

test("the wizard and Settings share one rule and show its message", () => {
  const rule = source("ui/useDownloadFolder.ts");
  assert.match(rule, /validate: validateDownloadDirectory/);
  assert.match(rule, /choice\.status === "unusable"[\s\S]*setFailed\(true\)/);
  for (const path of ["components/DownloadFolderSetup.tsx", "pages/settings/DownloadFolderField.tsx"]) {
    assert.match(source(path), /useDownloadFolder\("ui:/, path);
    assert.match(source(path), /failed && [\s\S]*role="alert"[\s\S]*t\("wizard\.folderError"\)/, path);
  }
});

test("Settings saves the folder only through the checked field", () => {
  const page = source("pages/SettingsPage.tsx");
  assert.deepEqual(page.match(/.*set\("savePath".*/g)?.map((line) => line.trim()), [
    '<DownloadFolderField folder={settings.savePath} onPick={onPickDirectory} onSave={(path) => set("savePath", path)} />',
  ]);
  const field = source("pages/settings/DownloadFolderField.tsx");
  // Typing edits a draft; only the end of editing runs the check.
  assert.match(field, /onChange=\{\(e\) => setDraft\(e\.target\.value\)\}/);
  assert.match(field, /onBlur=\{\(\) => void commitTyped\(\)\}/);
});
