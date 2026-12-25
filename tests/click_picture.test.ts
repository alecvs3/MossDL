import assert from "node:assert/strict";
import test from "node:test";
import { clickShare } from "../src/lib/clickPicture.ts";

test("a click is sent as a share of the picture, whatever size it is drawn at", () => {
  for (const scale of [0.5, 1, 1.75]) {
    const picture = { left: 40, top: 30, width: 400 * scale, height: 140 * scale };
    assert.deepEqual(clickShare({ clientX: 40 + 100 * scale, clientY: 30 + 70 * scale }, picture), { x: 0.25, y: 0.5 });
  }
});

test("a click beside the picture, or on one that is not drawn yet, is no answer", () => {
  assert.equal(clickShare({ clientX: 39, clientY: 40 }, { left: 40, top: 30, width: 400, height: 140 }), null);
  assert.equal(clickShare({ clientX: 40, clientY: 30 }, { left: 40, top: 30, width: 0, height: 0 }), null);
});
