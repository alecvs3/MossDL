// Sandboxed QuickJS (rquickjs) Odysee resolver.
function sanitize(s) {
  return String(s || "odysee_video").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "odysee", message: "Odysee video not found" };
  }
  const body = resp.body || "";

  let direct = null;
  let title = "";

  const contentM = body.match(/"contentUrl"\s*:\s*"(https?:\/\/[^"]+)"/i);
  if (contentM) direct = contentM[1].replace(/\\\//g, "/");
  if (!direct) {
    const cdnM = body.match(/https?:\/\/player\.odycdn\.com\/[^\s"'<>]+/i);
    if (cdnM) direct = cdnM[0];
  }

  const nameM = body.match(/"name"\s*:\s*"([^"]+)"/);
  if (nameM) title = nameM[1];
  if (!title) {
    const ogTitle = html.selectOne(body, "meta[property='og:title'], title");
    if (ogTitle) title = (ogTitle.attrs && ogTitle.attrs.content) || ogTitle.text || "";
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "odysee",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=odysee stream_url_not_found",
    };
  }

  const extM = direct.split("?")[0].match(/\.([a-z0-9]{2,5})$/i);
  const ext = extM ? "." + extM[1].toLowerCase() : ".mp4";
  const base = sanitize(title || "odysee_video");
  const filename = /\.[a-z0-9]{2,5}$/i.test(base) ? base : base + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: null,
      headers: { Referer: "https://odysee.com/" },
      accept_ranges: true,
    }],
  };
}
