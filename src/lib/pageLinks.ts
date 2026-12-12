// Splits pasted text into the links the Add window checks one by one.

// File extensions (including IANA TLDs like .py/.sh/.rs/.md/.zip) that must
// carry an explicit "/path", ":port", or "www." prefix to count as a link.
const EXTENSION_LIKE_SUFFIXES = new Set([
  "zip", "mov", "py", "sh", "rs", "md", "pl", "ps", "ai", "cc", "sx", "gz",
  "tv", "so", "bz", "js", "cs", "ts", "go", "pm", "rb", "php", "exe", "app",
  "dev", "cat", "bat", "cab", "mp", "ms", "gg", "java", "map",
  "mp4", "mkv", "avi", "webm", "mp3", "flac", "wav", "ogg", "m4a", "opus",
  "rar", "7z", "tar", "xz", "bz2", "txt", "log", "json", "yaml", "yml",
  "toml", "xml", "html", "htm", "css", "scss", "jsx", "tsx", "cpp", "hpp",
  "sql", "csv", "ini", "cfg", "conf", "env", "lock", "png", "jpg", "jpeg",
  "gif", "svg", "webp", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
  "dmg", "msi", "apk", "deb", "rpm", "dll", "dylib",
]);

const BARE_URL_RE = /^((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,24}|xn--[a-z0-9-]+))(:\d{1,5})?([/?#][^\s<>"']*)?$/i;

function looksLikeBareUrl(token: string): boolean {
  if (!token || token.includes("@") || token.includes("..") || /[^\x21-\x7e]/.test(token)) {
    return false;
  }
  const m = BARE_URL_RE.exec(token);
  if (!m) return false;
  const host = m[1].toLowerCase();
  const tld = m[2].toLowerCase();
  const port = m[3] || "";
  const suffix = m[4] || "";
  if (EXTENSION_LIKE_SUFFIXES.has(tld) && !(suffix.startsWith("/") || port || host.startsWith("www."))) {
    return false;
  }
  return true;
}

/** Split pasted text into distinct http(s)/magnet links, keeping order. */
export function splitPastedLinks(text: string): string[] {
  // A new scheme starts a new link even without whitespace ("…/a.ziphttps://…"),
  // except where links legitimately embed one: after "=", "/", "?", "&" or "%"
  // (shortlinks like "?url=https://…" or "/go/https://…").
  const found = text.match(/(?:https?:\/\/|magnet:\?)(?:(?!(?<![=/?&%])(?:https?:\/\/|magnet:\?))[^\s<>"'])+/gi) || [];
  const seen = new Set<string>();
  const links: string[] = [];
  for (const raw of found) {
    const link = raw.replace(/[),.;!?]+$/, "");
    if (!seen.has(link)) {
      seen.add(link);
      links.push(link);
    }
  }
  // Links typed without a scheme: apply bare-domain validation matching engine/linkgrabber.py
  // so code filenames ("service.py#L6575-6670", "media_hydrator.py") are never treated as links.
  if (!links.length) {
    for (const token of text.split(/\s+/)) {
      const t = token.replace(/[),;!?]+$/, "");
      if (looksLikeBareUrl(t) && !seen.has(t)) {
        seen.add(t);
        links.push(t);
      }
    }
  }
  return links;
}
