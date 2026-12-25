import assert from "node:assert/strict";
import { isFileName } from "../src/lib/fileKinds.ts";
import { bestTitle, extractUrlCandidates } from "../src/lib/titleScorer.ts";

for (const path of ["/a.rar", "/a.heic", "/a.nsp", "/a.z01", "/a.7z.001", "/A.EPUB", "/song.m4b"]) {
  assert.equal(isFileName(path), true, path);
}
for (const path of ["/index.php", "/a.html", "/three.js", "/release/1.2.3", "/", "/app-1.250"]) {
  assert.equal(isFileName(path), false, path);
}

// A name in a newer format is not outscored by the link's own name.
const url = "https://h.test/Real.zip";
assert.equal(
  bestTitle([{ text: "Holiday photos.heic", source: "provider" }, ...extractUrlCandidates(url)]),
  "Holiday photos.heic",
);

console.log("file kinds: ok");
