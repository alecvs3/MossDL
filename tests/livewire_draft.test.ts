import assert from "node:assert/strict";
import {
  clearMarkDraft,
  formatDraftSavedHint,
  LIVEWIRE_MARK_DRAFT_KEY,
  readMarkDraft,
  writeMarkDraft,
  type DraftStorageLike,
} from "../src/lib/livewire/hudLayer.ts";

function memoryStorage(): DraftStorageLike & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => {
      map.set(key, value);
    },
    removeItem: (key) => {
      map.delete(key);
    },
  };
}

function throwingStorage(): DraftStorageLike {
  const boom = () => {
    throw new Error("storage blocked");
  };
  return { getItem: boom, setItem: boom, removeItem: boom };
}

// Empty / missing draft returns null.
{
  const store = memoryStorage();
  assert.equal(readMarkDraft(store), null);
  assert.equal(readMarkDraft(null), null);
}

// Round-trips open composer with typed note and timestamp.
{
  const store = memoryStorage();
  const savedAt = 1_797_723_600_000;
  assert.equal(writeMarkDraft({ note: "appnetica felt slow", open: true, savedAt }, store), true);
  assert.deepEqual(readMarkDraft(store), { note: "appnetica felt slow", open: true, savedAt });
}

// Preserves non-empty note when composer is collapsed (open=false).
{
  const store = memoryStorage();
  const savedAt = 1_797_723_610_000;
  assert.equal(writeMarkDraft({ note: "still typing", open: false, savedAt }, store), true);
  assert.deepEqual(readMarkDraft(store), { note: "still typing", open: false, savedAt });
}

// Preserves open empty composer across reload.
{
  const store = memoryStorage();
  const savedAt = 1_797_723_615_000;
  assert.equal(writeMarkDraft({ note: "", open: true, savedAt }, store), true);
  assert.deepEqual(readMarkDraft(store), { note: "", open: true, savedAt });
}

// Closing with empty or whitespace-only note removes the stored entry cleanly.
{
  const store = memoryStorage();
  writeMarkDraft({ note: "draft", open: true, savedAt: 100 }, store);
  assert.equal(writeMarkDraft({ note: "   ", open: false, savedAt: 200 }, store), false);
  assert.equal(store.map.has(LIVEWIRE_MARK_DRAFT_KEY), false);
  assert.equal(readMarkDraft(store), null);
}

// Explicit clear removes saved draft.
{
  const store = memoryStorage();
  writeMarkDraft({ note: "to clear", open: true, savedAt: 100 }, store);
  assert.equal(clearMarkDraft(store), true);
  assert.equal(store.map.has(LIVEWIRE_MARK_DRAFT_KEY), false);
  assert.equal(readMarkDraft(store), null);
}

// Malformed or partial JSON payloads safely fall back to null.
{
  const store = memoryStorage();
  for (const bad of [
    "{not json",
    "[]",
    "null",
    JSON.stringify({ note: 42, open: true, savedAt: 1 }),
    JSON.stringify({ note: "ok", open: "yes", savedAt: 1 }),
    JSON.stringify({ note: "ok", open: true, savedAt: "now" }),
    JSON.stringify({ note: "   ", open: false, savedAt: 1 }),
  ]) {
    store.map.set(LIVEWIRE_MARK_DRAFT_KEY, bad);
    assert.equal(readMarkDraft(store), null);
  }
}

// Blocked/quota-exceeded storage never throws.
{
  const blocked = throwingStorage();
  assert.equal(readMarkDraft(blocked), null);
  assert.equal(writeMarkDraft({ note: "x", open: true, savedAt: 1 }, blocked), false);
  assert.equal(clearMarkDraft(blocked), false);
}

// Relative timestamp hints.
{
  const base = 1_797_723_600_000;
  assert.equal(formatDraftSavedHint(base, base), "just now");
  assert.equal(formatDraftSavedHint(base, base + 4_900), "just now");
  assert.equal(formatDraftSavedHint(base, base + 12_000), "12s ago");
  assert.equal(formatDraftSavedHint(base, base + 125_000), "2m ago");
  assert.equal(formatDraftSavedHint(base, base + 7_200_000), "2h ago");
  assert.equal(formatDraftSavedHint(base, base + 172_800_000), "2d ago");
}

console.log("livewire mark draft tests passed");
