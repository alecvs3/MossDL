// A link that is already in Downloads: what the user is told, and one request per user action.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import type { Task } from "../src/api.ts";
import { summarizeDuplicates } from "../src/figma/duplicateSummary.ts";
import { withActionKey } from "../src/lib/actionKey.ts";
import { sameFileElsewhere } from "../src/lib/otherHosts.ts";

const known = (id: string, status: "waiting" | "retried" | "finished", path: string | null = null) => ({
  task: { id, display_name: `${id}.zip`, source_url: `https://files.example/${id}`, duplicate: { status, existing_task_id: id, path } } as Task,
  again: () => id,
});

test("one link: its name, and what can be done", () => {
  const waiting = summarizeDuplicates([known("a", "waiting")]);
  assert.equal(waiting.message, "Already in Downloads: a.zip");
  assert.deepEqual([waiting.ids, waiting.again?.length, waiting.path], [["a"], 1, undefined]);
  const finished = summarizeDuplicates([known("a", "finished", "C:\\dl\\a.zip")]);
  assert.deepEqual([finished.message, finished.path], ["Already downloaded: a.zip", "C:\\dl\\a.zip"]);
  const retried = summarizeDuplicates([known("a", "retried")]);
  assert.deepEqual([retried.message, retried.again], ["Trying again: a.zip", undefined]);
});

test("many links: one summary with the numbers", () => {
  const { message, ids, again, path } = summarizeDuplicates([known("a", "waiting"), known("b", "finished", "C:\\b"), known("c", "retried")]);
  assert.equal(message, "Already in Downloads: 2 · Trying again: 1");
  assert.deepEqual([ids, again?.map((run) => run()), path], [["a", "b", "c"], ["a", "b"], undefined]);
});

test("a double click shares one key; the next action gets a new one", async () => {
  const keys: string[] = [];
  const add = (url: string) => withActionKey({ url }, async (key) => { await null; keys.push(key); });
  await Promise.all([add("a"), add("a"), add("b")]);
  await add("a");
  assert.equal(keys[0], keys[1]);
  assert.equal(new Set(keys).size, 3);
});

test("a failed request frees its key", async () => {
  const seen: string[] = [];
  const fail = () => withActionKey("x", async (key) => { seen.push(key); throw new Error("no"); });
  await assert.rejects(fail());
  await assert.rejects(fail());
  assert.notEqual(seen[0], seen[1]);
});

test("joining is offered only for a stopped download with the same name and size on another host", () => {
  const row = (id: string, url: string, over = {}) => ({ id, url, name: "Tool.zip", size: 5, status: "downloading", ...over }) as Parameters<typeof sameFileElsewhere>[0];
  const mine = row("1", "https://pixeldrain.com/u/x");
  const stopped = row("2", "https://files.example/t", { status: "needs_user", name: "tool.zip" });
  assert.equal(sameFileElsewhere(mine, [mine, stopped])?.id, "2");
  for (const over of [{ size: 6 }, { name: "other.zip" }, { status: "downloading" }, { url: "https://www.pixeldrain.com/u/y" }, { selectedItemIds: ["1"] }]) {
    assert.equal(sameFileElsewhere(mine, [mine, { ...stopped, ...over } as typeof stopped]), undefined, JSON.stringify(over));
  }
  assert.equal(sameFileElsewhere({ ...mine, size: 0 }, [mine, { ...stopped, size: 0 }]), undefined);
});

test("a plain file link keeps to the fields Rust adds by itself", () => {
  const read = (file: string) => readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
  const native = [...read("src/api.ts").match(/NATIVE_ADD_OPTIONS = new Set\(\[([^\]]*)\]/)![1].matchAll(/"(\w+)"/g)].map((m) => m[1]).sort();
  const rust = read("src-tauri/crates/control-plane/src/control_plane/direct_intake.rs").match(/const ADD_OPTIONS: &\[&str\] = &\[([^\]]*)\]/)![1];
  assert.deepEqual(native, [...rust.matchAll(/"(\w+)"/g)].map((m) => m[1]).sort());
});
