#!/usr/bin/env node
/**
 * TypeScript AST scanner for hardcoded user-facing English strings in src/**\/*.tsx.
 * Uses the repo's installed `typescript` compiler API (zero extra deps).
 *
 * Usage:
 *   node scripts/i18n_ast_scan.mjs              # prints summary by file
 *   node scripts/i18n_ast_scan.mjs --details    # prints every finding
 */
import fs from "node:fs";
import path from "node:path";
import ts from "typescript";

const ROOT = path.resolve(import.meta.dirname, "..");
const SRC_DIR = path.join(ROOT, "src");
const DETAILS = process.argv.includes("--details");

const USER_ATTRS = new Set([
  "title",
  "placeholder",
  "aria-label",
  "alt",
  "label",
  "sub",
  "tooltip",
  "description",
  "emptyText",
]);

const IGNORE_EXACT = new Set([
  "MossDL",
  "HTTP",
  "HTTPS",
  "SOCKS5",
  "WireGuard",
  "Clearcote",
  "Camoufox",
  "Click'N'Load",
  "CNL",
  "CNL2",
  "yt-dlp",
  "FFmpeg",
  "Node.js",
  "Inter",
  "Roboto",
  "Segoe UI",
  "JetBrains Mono",
  "TI",
  "PD",
  "WebM",
  "MP3",
  "M4A (AAC)",
  "Opus",
  "320 kbps",
  "192 kbps",
  "128 kbps",
  "en",
  "Google Chrome",
  "Microsoft Edge",
  "Mozilla Firefox",
  "Brave",
  "Ctrl F",
  "Python",
  "Rust",
  "MB/s",
  "FlareSolverr",
  "ms",
  "Mega",
  "1Fichier",
  "Rapidgator",
  "MediaFire",
  "SID=...",
]);

function walkTsx(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walkTsx(full, out);
    else if (entry.name.endsWith(".tsx")) out.push(full);
  }
  return out;
}

function isLikelyUserText(text) {
  const trimmed = text.trim();
  if (trimmed.length < 2) return false;
  if (IGNORE_EXACT.has(trimmed)) return false;
  if (/^https?:\/\//.test(trimmed)) return false;
  if (/^[a-z0-9._-]+$/i.test(trimmed) && (trimmed.includes(".") || trimmed.includes("-") || trimmed.includes("_"))) {
    return false;
  }
  return /[A-Za-z]{2,}/.test(trimmed);
}

const findings = [];
for (const file of walkTsx(SRC_DIR)) {
  const rel = path.relative(ROOT, file).replace(/\\/g, "/");
  const code = fs.readFileSync(file, "utf8");
  const sf = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

  function visit(node) {
    if (ts.isJsxText(node) && isLikelyUserText(node.text)) {
      const { line } = sf.getLineAndCharacterOfPosition(node.getStart());
      findings.push({ file: rel, line: line + 1, kind: "JsxText", text: node.text.trim().slice(0, 60) });
    } else if (ts.isJsxAttribute(node) && USER_ATTRS.has(node.name.getText(sf))) {
      if (node.initializer && ts.isStringLiteral(node.initializer) && isLikelyUserText(node.initializer.text)) {
        const { line } = sf.getLineAndCharacterOfPosition(node.getStart());
        findings.push({
          file: rel,
          line: line + 1,
          kind: `attr:${node.name.getText(sf)}`,
          text: node.initializer.text.trim().slice(0, 60),
        });
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(sf);
}

const byFile = new Map();
for (const f of findings) {
  byFile.set(f.file, (byFile.get(f.file) ?? 0) + 1);
}

const sorted = [...byFile.entries()].sort((a, b) => b[1] - a[1]);
console.log(`Scanned TSX files: ${findings.length} hardcoded string candidate(s) across ${sorted.length} file(s).`);
for (const [file, count] of sorted.slice(0, 20)) {
  console.log(`  ${String(count).padStart(4)}  ${file}`);
}
if (DETAILS) {
  for (const f of findings) {
    console.log(`${f.file}:${f.line} [${f.kind}] ${JSON.stringify(f.text)}`);
  }
}
