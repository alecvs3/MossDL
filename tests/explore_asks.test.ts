import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { reasonText } from "../src/figma/pages/explore/exploreAsks.ts";

// The sentences come from the engine, so read them there: rewording one side must fail here.
const engine = readFileSync(new URL("../engine/explore_form_dialogs.py", import.meta.url), "utf8");
const drive = /DRIVE_KEY = "(.+)"/.exec(engine)![1];
const field = /f"(The site asks for .+)"\)/.exec(engine)![1].replace(/\{.+?\}/, "API Key");
const t = ((key: string, options?: Record<string, string>) => key + (options ? `:${options.field}` : "")) as never;

assert.equal(reasonText(drive, t), "exploreExt.asksForDrive");
assert.equal(reasonText(field, t), "exploreExt.asksForField:API Key");
assert.equal(reasonText("Direct media file", t), "Direct media file");
console.log("explore_asks: ok");
