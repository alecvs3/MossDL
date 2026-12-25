import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";

// The hook's file imports React and the window's API, so its rule is taken out and run by itself.
const source = readFileSync(new URL("../src/figma/pages/explore/useExploreData.ts", import.meta.url), "utf8").replaceAll("\r\n", "\n");
const normalize = source.match(/const normalizeUrl = .*;/)![0];
const rule = source.match(/export function endsWhereItBegan[\s\S]*?\n}\n/)![0].replace("export ", "");
const endsWhereItBegan = new Function(`${stripTypeScriptTypes(`${normalize}\n${rule}`)}; return endsWhereItBegan;`)() as
  (finalUrl: string | null | undefined, target: string, method?: string | null) => boolean;

const PAGE = "https://games.example.test/download";

test("a form that answers on its own address is opened as a new page", () => {
  assert.equal(endsWhereItBegan(PAGE, PAGE, "POST"), false);
  assert.equal(endsWhereItBegan(`${PAGE}/`, PAGE, "post"), false);
});

test("a link that ends where it began stays a dead end", () => {
  assert.equal(endsWhereItBegan(`${PAGE}/#top`, PAGE, "GET"), true);
  assert.equal(endsWhereItBegan(PAGE, PAGE), true);
  assert.equal(endsWhereItBegan(PAGE, PAGE, null), true);
  assert.equal(endsWhereItBegan("https://host.example.test/file", PAGE, "GET"), false);
});

test("Follow uses the rule both to stop and to open the answer", () => {
  assert.match(source, /const nothingNew = endsWhereItBegan\(result\.final_url, target,/);
  assert.match(source, /!result\.captcha &&\s+nothingNew;/);
  assert.match(source, /pageAfterFollow\(\{\s+result, autoExploreFinal, viaBrowser, target, startedOn: browserStart, method,/);
});
