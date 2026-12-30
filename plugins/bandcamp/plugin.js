// Sandboxed QuickJS (rquickjs) Bandcamp track/album resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&")
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function sanitizeName(s) {
  return String(s || "track")
    .replace(/[<>:"/\\|?*]+/g, "_")
    .trim();
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "bandcamp", message: "Bandcamp page not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "bandcamp", message: "Bandcamp rate limited" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "bandcamp",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "Bandcamp requires interactive browser verification (Client Challenge)",
    };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  if (
    body.indexOf("<title>Client Challenge</title>") !== -1 ||
    body.indexOf("/_fs-ch-") !== -1 ||
    body.indexOf("fastly-challenge") !== -1 ||
    resp.status === 202 ||
    resp.status === 403
  ) {
    return {
      outcome: "needs_captcha",
      provider: "bandcamp",
      kind: "browser_session",
      page_url: finalUrl,
      site_key: null,
      reason: "Bandcamp requires interactive browser verification (Client Challenge)",
    };
  }

  let tralbum = null;
  const el = html.selectOne(body, "[data-tralbum]");
  if (el && el.attrs && el.attrs["data-tralbum"]) {
    try {
      tralbum = JSON.parse(el.attrs["data-tralbum"]);
    } catch (_) {}
  }
  if (!tralbum) {
    const m = body.match(/data-tralbum=["']([^"']+)["']/i);
    if (m) {
      try {
        tralbum = JSON.parse(unescapeHtml(m[1]));
      } catch (_) {}
    }
  }

  const items = [];
  if (tralbum && Array.isArray(tralbum.trackinfo)) {
    for (let i = 0; i < tralbum.trackinfo.length; i++) {
      const t = tralbum.trackinfo[i];
      if (!t || !t.file) continue;
      const streamUrl = t.file["mp3-128"] || t.file["mp3-v0"] || Object.values(t.file)[0];
      if (!streamUrl) continue;
      const rawTitle = sanitizeName(t.title || ("track_" + (i + 1)));
      const filename = /\.[a-z0-9]{2,5}$/i.test(rawTitle) ? rawTitle : rawTitle + ".mp3";
      items.push({
        source_url: inputUrl,
        direct_url: url.resolve(finalUrl, streamUrl),
        filename: filename,
        size: null,
        headers: { Referer: finalUrl },
        accept_ranges: true,
        item_id: t.id != null ? String(t.id) : null,
      });
    }
  }

  if (items.length === 0) {
    if (tralbum) {
      return {
        outcome: "needs_user",
        provider: "bandcamp",
        kind: "browser_handoff",
        message: "Bandcamp track has no free stream available",
        details: { url: finalUrl, reason: "no_streamable_tracks" },
      };
    }
    if (body.indexOf("bandcamp") === -1) {
      return {
        outcome: "needs_captcha",
        provider: "bandcamp",
        kind: "browser_session",
        page_url: finalUrl,
        site_key: null,
        reason: "Bandcamp requires interactive browser verification (Client Challenge)",
      };
    }
    return {
      outcome: "needs_user",
      provider: "bandcamp",
      kind: "browser_handoff",
      message: "Bandcamp page has no downloadable streams",
      details: { url: finalUrl, reason: "no_tralbum_streams" },
    };
  }
  return { items: items };
}
