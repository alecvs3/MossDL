import assert from "node:assert/strict";
import { splitPastedLinks } from "../src/lib/pageLinks.ts";

assert.deepEqual(
  splitPastedLinks("see https://a.example/x.zip, and\nhttps://b.example/y (mirror) https://a.example/x.zip"),
  ["https://a.example/x.zip", "https://b.example/y"],
);
assert.deepEqual(splitPastedLinks("datanodes.to/abc/file.rar"), ["datanodes.to/abc/file.rar"]);
assert.deepEqual(
  splitPastedLinks("https://a.example/x.ziphttps://b.example/f.exe"),
  ["https://a.example/x.zip", "https://b.example/f.exe"],
  "links pasted back to back are split",
);
for (const embedded of ["https://go.example/?url=https://t.example/f.zip", "https://s.example/go/https://t.example/f.zip"]) {
  assert.deepEqual(splitPastedLinks(embedded), [embedded], "shortlinks that embed a target stay whole");
}
assert.deepEqual(splitPastedLinks("magnet:?xt=urn:btih:abc"), ["magnet:?xt=urn:btih:abc"]);
assert.deepEqual(splitPastedLinks("   "), []);

console.log("Pasted link splitting tests passed");
