/**
 * Deterministic pseudo-localization for QA (`qps-ploc` & `qps-plocm`).
 *
 * - Protects `{{placeholders}}`, HTML/JSX tags, and Do-Not-Translate brand/protocol tokens.
 * - Accents Latin letters so any remaining plain English text immediately stands out.
 * - Expands strings by ~35-40% and wraps with `[!! ... !!]` so clipped buttons/headers are obvious.
 */

const CHAR_MAP: Record<string, string> = {
  a: "à", b: "ƀ", c: "ç", d: "ď", e: "é", f: "ƒ", g: "ĝ", h: "ĥ",
  i: "î", j: "ĵ", k: "ķ", l: "ĺ", m: "ɱ", n: "ñ", o: "ô", p: "ƥ",
  q: "ǫ", r: "ŕ", s: "ş", t: "ţ", u: "û", v: "ṽ", w: "ŵ", x: "ẋ",
  y: "ý", z: "ž",
  A: "À", B: "Ɓ", C: "Ç", D: "Ď", E: "É", F: "Ƒ", G: "Ĝ", H: "Ĥ",
  I: "Î", J: "Ĵ", K: "Ķ", L: "Ĺ", M: "Ṁ", N: "Ñ", O: "Ô", P: "Ƥ",
  Q: "Ǫ", R: "Ŕ", S: "Ş", T: "Ţ", U: "Û", V: "Ṽ", W: "Ŵ", X: "Ẋ",
  Y: "Ý", Z: "Ž",
};

const DNT_REGEX =
  /(\{\{[^}]+\}\}|<[^>]+>|\b(?:MossDL|Click'N'Load|CNL2?|yt-dlp|FFmpeg|HTTPS?|HLS|DASH|M3U8|MP4|MKV|JSONL?|SHA-256|MD5|SOCKS5|WireGuard|VPN|URL|API|CLI|CORS|TLS|DNS|Clearcote|Camoufox|Node\.js)\b)/g;

export function pseudoLocalizeString(input: string): string {
  if (!input || !input.trim()) return input;

  const parts = input.split(DNT_REGEX);
  const transformed = parts
    .map((part, index) => {
      // Odd indices are matched protected tokens
      if (index % 2 === 1) return part;
      let out = "";
      for (const ch of part) {
        out += CHAR_MAP[ch] ?? ch;
      }
      return out;
    })
    .join("");

  const padLen = Math.max(2, Math.round(input.length * 0.35));
  const pad = "~".repeat(Math.min(padLen, 16));
  return `[!! ${transformed} ${pad} !!]`;
}

export function pseudoLocalizeBundle<T>(node: T): T {
  if (typeof node === "string") {
    return pseudoLocalizeString(node) as unknown as T;
  }
  if (Array.isArray(node)) {
    return node.map((item) => pseudoLocalizeBundle(item)) as unknown as T;
  }
  if (node && typeof node === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(node as Record<string, unknown>)) {
      out[k] = pseudoLocalizeBundle(v);
    }
    return out as T;
  }
  return node;
}
