// Sandboxed QuickJS (rquickjs) PostImg resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  if (inputUrl.indexOf("i.postimg.cc") !== -1) {
    const segs = inputUrl.split("?")[0].split("/").filter(Boolean);
    const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "image.jpg";
    return {
      items: [{
        source_url: inputUrl,
        direct_url: inputUrl,
        filename: fname,
        accept_ranges: true,
      }],
    };
  }

  if (inputUrl.indexOf("/gallery/") !== -1) {
    const segs = inputUrl.split("?")[0].split("/").filter(Boolean);
    const albumId = segs[segs.length - 1] || "";
    if (albumId) {
      const r = http.post("https://postimg.cc/json", {
        headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
        body: "action=list&album=" + encodeURIComponent(albumId) + "&page=1",
      });
      if (r.status >= 200 && r.status < 300) {
        try {
          const data = JSON.parse(r.body || "{}");
          const images = data.images || [];
          const items = [];
          for (let i = 0; i < images.length; i++) {
            const id = images[i][0];
            items.push({
              source_url: inputUrl,
              direct_url: "https://postimg.cc/" + id,
              filename: String(id),
              accept_ranges: true,
              item_id: String(id),
            });
          }
          if (items.length) return { items: items };
        } catch (_) {}
      }
    }
  }

  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "postimg", message: "PostImg image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "postimg",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const m = text.match(/id=["']download["'][^>]*href=["']([^"']+)["']/i) ||
            text.match(/href=["']([^"']+)["'][^>]*id=["']download["']/i) ||
            text.match(/property=["']og:image["'][^>]*content=["']([^"']+)["']/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "postimg",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=postimg image_not_found",
    };
  }
  const direct = unescapeHtml(m[1]);
  const segs = direct.split("?")[0].split("/").filter(Boolean);
  const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "image.jpg";
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      accept_ranges: true,
    }],
  };
}
