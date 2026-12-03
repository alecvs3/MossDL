// Splits pasted text into the links the Add window checks one by one.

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
  // Links typed without a scheme: each dotted token goes to the engine, which
  // adds https:// or rejects it (engine/linkgrabber.py is the one parser).
  if (!links.length) {
    for (const token of text.split(/\s+/)) {
      const t = token.replace(/[),;!?]+$/, "");
      if (t.includes(".") && !seen.has(t)) { seen.add(t); links.push(t); }
    }
  }
  return links;
}
